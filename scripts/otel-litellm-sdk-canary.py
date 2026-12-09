"""Isolated native LiteLLM SDK privacy/mTLS canary, not production SDK coverage.

Only a synthetic mock completion: no real LLM request, user data or API token.
SDK metric/event exporters stay disabled. The synthetic root is deliberately an
ERROR sampling canary, not an assertion that a real application failed.
"""

from typing import TYPE_CHECKING, cast, override

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider

import contextlib
import io
import json
import logging
import time

MARKERS = (
    "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED",
    "OTEL_CANARY_PRIVATE_RESPONSE_MUST_NOT_BE_CAPTURED",
    "otel-canary-not-a-real-credential",
)
MIN_ENDED_SPANS = 2


def make_audit(audit: "dict[str, object]") -> "type":
    """Build the span processor recording synthetic spans and marker leakage."""
    from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

    class SourcePrivacyAudit(SpanProcessor):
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
        def force_flush(self, _timeout_millis: int = 30000) -> bool:
            """Nothing queued; the audit records eagerly."""
            return True

    return SourcePrivacyAudit


def run() -> None:
    """Trace one synthetic mock completion through the installed LiteLLM SDK.

    The trailing sleep gives the library's bounded asynchronous
    logging callback a chance to finish.
    """
    logging.disable(logging.CRITICAL)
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
        if handler.config.enable_metrics or handler.config.enable_events:
            msg = "Duplicate metrics or message events must not be enabled"
            raise ValueError(msg)
        source_audit: dict[str, object] = {
            "endedSpans": 0,
            "sensitiveSyntheticContentFoundAtSource": False,
        }
        provider = cast("TracerProvider", vars(handler)["_tracer_provider"])
        provider.add_span_processor(make_audit(source_audit)())
        litellm.callbacks = [handler]
        tracer = trace.get_tracer("homelab.synthetic.litellm-validation")
        with tracer.start_as_current_span("homelab.synthetic.litellm-sdk-validation") as parent:
            is_synthetic = True
            parent.set_attribute("homelab.synthetic", is_synthetic)
            parent.set_status(Status(StatusCode.ERROR, "synthetic mandatory-sampling canary"))
            trace_id = format(parent.get_span_context().trace_id, "032x")
            parent_id = format(parent.get_span_context().span_id, "016x")
            litellm.completion(
                model="openai/gpt-4o-mini",
                messages=[
                    {
                        "role": "user",
                        "content": "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED",
                    }
                ],
                mock_response="OTEL_CANARY_PRIVATE_RESPONSE_MUST_NOT_BE_CAPTURED",
                api_key="otel-canary-not-a-real-credential",
                metadata={"litellm_parent_otel_span": parent},
            )
            time.sleep(3)
        flushed = provider.force_flush(timeout_millis=10000)
    valid = (
        flushed is True
        and cast("int", source_audit["endedSpans"]) >= MIN_ENDED_SPANS
        and not source_audit["sensitiveSyntheticContentFoundAtSource"]
    )
    print(
        json.dumps(
            {
                "success": valid,
                "traceId": trace_id,
                "parentSpanId": parent_id,
                "sourcePrivacyAudit": source_audit,
                "mockProviderOnly": True,
                "realLlmRequests": 0,
                "realApiTokensUsed": False,
                "dedicatedClientMtlsCredentialUsed": True,
                "productionApplicationSdkCoverageVerified": False,
                "backendInternalChildSpanAndPrivacyVerificationStillRequired": True,
            }
        )
    )
    if not valid:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        run()
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        print(
            json.dumps(
                {
                    "success": False,
                    "errorType": type(error).__name__,
                    "realLlmRequests": 0,
                    "productionApplicationSdkCoverageVerified": False,
                }
            )
        )
        raise SystemExit(1) from error
