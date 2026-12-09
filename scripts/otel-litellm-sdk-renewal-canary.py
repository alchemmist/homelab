"""Same-instance native HTTP SDK leaf reload canary, no Deployment patch rights.

Connection: close forces fresh handshakes. A transparent test-only observation
of SSLContext.load_cert_chain records only the public PEM hash; normal certificate
loading/verification is never replaced. Model responses are synthetic mocks.
"""

from typing import TYPE_CHECKING, cast, override

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from opentelemetry.sdk.trace import TracerProvider

import contextlib
import hashlib
import io
import json
import logging
import os
import ssl
import time
from pathlib import Path

PROGRESS = Path("/run/otel-test/renewal-progress.json")
MARKERS = [
    "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED",
    "OTEL_CANARY_PRIVATE_RESPONSE_MUST_NOT_BE_CAPTURED",
    "otel-canary-not-a-real-credential",
]
MIN_ENDED_SPANS = 4


def certificate_hash() -> str:
    """Return the current SHA-256 fingerprint of the mounted leaf certificate."""
    return hashlib.sha256(Path("/etc/otel-client/tls.crt").read_bytes()).hexdigest()


def record(value: "Mapping[str, object]") -> None:
    """Persist one canary progress document to the progress sidecar file."""
    temporary = PROGRESS.with_suffix(".new")
    temporary.write_text(json.dumps(value))
    temporary.replace(PROGRESS)


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def await_projected_leaf(*, previous: str) -> str:
    """Wait until the projected mirror leaf replaces the previous hash."""
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        observed_hash = certificate_hash()
        if observed_hash != previous:
            return observed_hash
        time.sleep(2)
    message = "Projected mirror leaf did not change before deadline"
    raise ValueError(message)


def make_audit(audit: "dict[str, object]") -> "type":
    """Build the span processor recording doubled spans and marker leakage."""
    from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

    class PrivacyAudit(SpanProcessor):
        @override
        def on_start(self, span: object, parent_context: object = None) -> None:
            """Nothing to record at span start."""

        @override
        def on_end(self, span: ReadableSpan) -> None:
            """Count ended spans and flag leaked synthetic markers."""
            ended: int = int(cast("int", audit["endedSpans"]))
            audit["endedSpans"] = ended + 1
            if any(marker in span.to_json() for marker in MARKERS):
                audit["sensitiveSyntheticContentFoundAtSource"] = True

        @override
        def shutdown(self) -> None:
            """Nothing to flush or close."""

        @override
        def force_flush(self, timeout_millis: int = 30000) -> bool:
            """Nothing queued; the audit records eagerly."""
            return True

    return PrivacyAudit


def run() -> None:
    """Prove the same native SDK instance reloads a rotated client leaf.

    The provider, exporter and session are not recreated between
    batches.
    """
    logging.disable(logging.CRITICAL)
    require(
        os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "").lower() == "connection=close",
        "Fresh native HTTP client handshakes required for leaf reload proof",
    )
    loaded: list[str] = []
    original_loader = ssl.SSLContext.load_cert_chain

    def observe_loader(
        context: ssl.SSLContext,
        certfile: "str | os.PathLike[str]",
        keyfile: "str | bytes | os.PathLike[str] | None" = None,
        password: "str | bytes | bytearray | Callable[[], str | bytes | bytearray] | None" = None,
    ) -> object:
        """Observe one native client leaf load, hashing the public PEM only."""
        public_hash = hashlib.sha256(Path(certfile).read_bytes()).hexdigest()
        result = original_loader(context, certfile, keyfile, password)
        loaded.append(public_hash)
        return result

    def wrapped_loader(
        context: ssl.SSLContext,
        certfile: "str | os.PathLike[str]",
        keyfile: "str | bytes | os.PathLike[str] | None" = None,
        password: "str | bytes | bytearray | Callable[[], str | bytes | bytearray] | None" = None,
    ) -> None:
        """Load the client leaf while the observation records the public hash."""
        observe_loader(context, certfile, keyfile, password)

    object.__setattr__(ssl.SSLContext, "load_cert_chain", wrapped_loader)
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        import litellm
        from litellm.integrations.opentelemetry import OpenTelemetry
        from opentelemetry import trace
        from opentelemetry.trace import Status, StatusCode

        litellm.turn_off_message_logging = True
        litellm.set_verbose = False
        handler = OpenTelemetry()
        require(
            not handler.config.enable_metrics and not handler.config.enable_events,
            "SDK metrics/events must remain disabled",
        )
        audit: dict[str, object] = {
            "endedSpans": 0,
            "sensitiveSyntheticContentFoundAtSource": False,
        }
        provider = cast("TracerProvider", vars(handler)["_tracer_provider"])
        provider.add_span_processor(make_audit(audit)())
        litellm.callbacks = [handler]
        tracer = trace.get_tracer("homelab.synthetic.sdk-leaf-renewal")
        traces = []

        def completion() -> None:
            with tracer.start_as_current_span("homelab.synthetic.litellm-sdk-validation") as parent:
                is_synthetic = True
                parent.set_attribute("homelab.synthetic", is_synthetic)
                parent.set_status(Status(StatusCode.ERROR, "synthetic mandatory-sampling canary"))
                entry = {
                    "traceId": format(parent.get_span_context().trace_id, "032x"),
                    "parentSpanId": format(parent.get_span_context().span_id, "016x"),
                }
                litellm.completion(
                    model="openai/gpt-4o-mini",
                    messages=[{"role": "user", "content": MARKERS[0]}],
                    mock_response=MARKERS[1],
                    api_key=MARKERS[2],
                    metadata={"litellm_parent_otel_span": parent},
                )
                time.sleep(3)
            require(
                provider.force_flush(timeout_millis=10000),
                "Native SDK flush did not complete",
            )
            traces.append(entry)

        old = certificate_hash()
        completion()
        require(old in loaded, "Initial native SDK handshake did not load the mounted leaf")
        record(
            {
                "phase": "await-new-projected-leaf",
                "oldCertificateSHA256": old,
                "traces": traces,
            }
        )
        new = await_projected_leaf(previous=old)
        completion()
        require(
            new in loaded
            and vars(handler)["_tracer_provider"] is provider
            and not audit["sensitiveSyntheticContentFoundAtSource"]
            and cast("int", audit["endedSpans"]) >= MIN_ENDED_SPANS,
            "Same-instance native SDK credential reload/source privacy failed",
        )
    object.__setattr__(ssl.SSLContext, "load_cert_chain", original_loader)
    result = {
        "success": True,
        "sameNativeSdkProviderAndExporterInstance": True,
        "oldCertificateSHA256": old,
        "newCertificateSHA256": new,
        "oldAndNewLeafLoadedByNativeTlsStack": old in loaded and new in loaded,
        "connectionCloseEnabled": True,
        "sourcePrivacyAudit": audit,
        "traces": traces,
        "applicationDeploymentsPatched": False,
        "privateKeysSavedOrLogged": False,
        "realLlmRequests": 0,
        "productionApplicationSdkCoverageVerified": False,
        "backendProofForBothTracesStillRequired": True,
    }
    record(result)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        run()
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        result = {
            "success": False,
            "errorType": type(error).__name__,
            "privateKeysSavedOrLogged": False,
            "productionApplicationSdkCoverageVerified": False,
        }
        record(result)
        print(json.dumps(result))
        raise SystemExit(1) from error
