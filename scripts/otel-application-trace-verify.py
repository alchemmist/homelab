"""Verify isolated native SDK child spans and negative synthetic-content tests.

This is NOT certification of production application SDK coverage. Raw response
stays root-only; stdout contains only span names/counts, IDs and booleans.

JSON span kinds can be malformed containers, so they are
compared by equality, not by hash. _Span/_Report/_Record
name a decoded OTLP span, the mutable verification report
each summarizer emits, and the (span, enclosing resource
service.name) pairs accumulated per trace.

Needs cluster Service DNS. On qualified hosts use the unit-private resolver;
see docs/observability/logging/logging-coverage-acceptance.md.
"""

import argparse
import base64
import json
import os
import re
import ssl
import sys
import urllib.request
from pathlib import Path
from typing import cast, override

SERVER_SPAN_KINDS: tuple[object, ...] = (2, "SPAN_KIND_SERVER", "SERVER")

type _Span = dict[str, object]
type _Report = dict[str, object]
type _Record = tuple[_Span, str | None]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the native client certificate scoped to the selected Service."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Reject redirects, including POST-to-GET rewrites."""


def identifier(value: str) -> str:
    """Normalize a W3C hex id, decoding a base64 id to hex first."""
    if re.fullmatch(r"[0-9a-fA-F]{16}|[0-9a-fA-F]{32}", value):
        return value.lower()
    return base64.b64decode(value, validate=True).hex()


def summarize(
    document: object,
    trace_id: str,
    parent_id: str,
    service_name: str = "homelab-litellm-sdk-canary",
    root_name: str = "homelab.synthetic.litellm-sdk-validation",
    child_name: str | None = None,
) -> _Report:
    """Summarize an isolated synthetic SDK canary trace for child-span proof."""
    text = json.dumps(document)
    forbidden = [
        "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED",
        "OTEL_CANARY_PRIVATE_RESPONSE_MUST_NOT_BE_CAPTURED",
        "otel-canary-not-a-real-credential",
    ]
    spans: list[_Span] = []
    services: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for entry in cast("list[_Span]", value.get("attributes", [])):
                if entry.get("key") == "service.name":
                    service = cast("_Span", entry.get("value", {})).get("stringValue")
                    if isinstance(service, str):
                        services.add(service)
            if all(key in value for key in ["traceId", "spanId", "name"]):
                spans.append(cast("_Span", value))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(document)
    children = [
        span
        for span in spans
        if span.get("parentSpanId")
        and identifier(cast("str", span["traceId"])) == trace_id
        and identifier(cast("str", span["parentSpanId"])) == parent_id
        and span["name"] != root_name
        and (child_name is None or span["name"] == child_name)
    ]
    roots = [
        span
        for span in spans
        if identifier(cast("str", span["spanId"])) == parent_id
        and identifier(cast("str", span["traceId"])) == trace_id
        and span["name"] == root_name
    ]
    report: _Report = {
        "success": bool(roots and children)
        and service_name in services
        and not any(marker in text for marker in forbidden),
        "traceId": trace_id,
        "parentSpanId": parent_id,
        "spanCount": len(spans),
        "serviceNames": sorted(services),
        "internalLibraryChildSpanNames": sorted({cast("str", span["name"]) for span in children}),
        "internalLibraryChildVerified": bool(children),
        "sensitiveSyntheticContentFound": any(marker in text for marker in forbidden),
        "productionApplicationSdkCoverageVerified": False,
        "mockProviderOnly": True,
        "dedicatedClientMtlsCredentialUsed": True,
        "realLlmApiTokensUsed": False,
    }
    return report


def walk_litellm_records(
    value: object, trace_id: str, records: list[_Record], service: str | None = None
) -> None:
    """Accumulate spans of one trace, tagging the enclosing resource service."""
    if isinstance(value, dict):
        resource = cast("_Span", value.get("resource", {}))
        for attribute in cast("list[_Span]", resource.get("attributes", [])):
            if attribute.get("key") == "service.name":
                candidate = cast("_Span", attribute.get("value", {})).get("stringValue")
                if isinstance(candidate, str):
                    service = candidate
        if (
            all(key in value for key in ["traceId", "spanId", "name"])
            and identifier(cast("str", value["traceId"])) == trace_id
        ):
            records.append((cast("_Span", value), service))
        for child in value.values():
            walk_litellm_records(child, trace_id, records, service)
    elif isinstance(value, list):
        for child in value:
            walk_litellm_records(child, trace_id, records, service)


def summarize_production_litellm(
    document: object, trace_id: str, parent_id: str, *, inference: bool = False
) -> _Report:
    """Summarize a production LiteLLM SDK trace, optionally asserting inference success."""
    records: list[_Record] = []
    walk_litellm_records(document, trace_id, records)
    by_id = {identifier(cast("str", span["spanId"])): span for span, _ in records}
    roots = [
        span
        for span, service in records
        if service == "homelab-live-sdk-probe"
        and identifier(cast("str", span["spanId"])) == parent_id
        and span["name"] == "homelab.synthetic.live-sdk-validation"
    ]

    def descendant(span: _Span) -> bool:
        if identifier(cast("str", span["spanId"])) == parent_id:
            return False
        seen = {identifier(cast("str", span["spanId"]))}
        while span.get("parentSpanId"):
            parent = identifier(cast("str", span["parentSpanId"]))
            if parent == parent_id:
                return True
            if parent in seen or parent not in by_id:
                return False
            seen.add(parent)
            span = by_id[parent]
        return False

    children = [span for span, service in records if service == "litellm" and descendant(span)]
    private_found = any(
        marker in json.dumps(document)
        for marker in [
            "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED",
            "OTEL_CANARY_PRIVATE_RESPONSE_MUST_NOT_BE_CAPTURED",
            "otel-canary-not-a-real-credential",
        ]
    )
    native_vllm = [
        span
        for span, service in records
        if service == "vllm" and span["name"] == "llm_request" and descendant(span)
    ]
    valid = (
        len(roots) == 1
        and len(by_id) == len(records)
        and bool(children)
        and not private_found
        and any(span["name"] == "Received Proxy Server Request" for span in children)
    )
    if inference:
        valid = valid and any(span["name"] == "litellm_request" for span in children)
    report: _Report = {
        "success": valid,
        "traceId": trace_id,
        "parentSpanId": parent_id,
        "spanCount": len(records),
        "serviceNames": sorted({service for _, service in records if service}),
        "productionInternalChildSpanNames": sorted(
            {cast("str", span["name"]) for span in children}
        ),
        "productionLitellmHttpAuthRouterErrorPathVerified": valid and not inference,
        "sensitiveSyntheticContentFound": private_found,
        "nativeVllmDescendantInSameTraceVerified": bool(native_vllm) and valid,
        "crossProcessW3cParentChildVerified": valid,
        "productionInferenceSuccessPathVerified": valid and inference,
        "allApplicationSdkCoverageComplete": False,
        "ingressSpansUsedAsInternalSdkProof": False,
    }
    return report


def summarize_native_production(
    document: object,
    trace_id: str,
    parent_id: str,
    root_service: str = "homelab-live-vllm-probe",
    root_name: str = "homelab.synthetic.production-vllm-request",
    target_service: str = "vllm",
    target_name: str = "llm_request",
    *,
    require_server_kind: bool = False,
) -> _Report:
    """Summarize a production native-request trace for one target service span."""
    records: list[_Record] = []

    def walk(value: object, service: str | None = None) -> None:
        if isinstance(value, dict):
            resource = cast("_Span", value.get("resource", {}))
            for attribute in cast("list[_Span]", resource.get("attributes", [])):
                if attribute.get("key") == "service.name":
                    candidate = cast("_Span", attribute.get("value", {})).get("stringValue")
                    if isinstance(candidate, str):
                        service = candidate
            if (
                all(key in value for key in ["traceId", "spanId", "name"])
                and identifier(cast("str", value["traceId"])) == trace_id
            ):
                records.append((cast("_Span", value), service))
            for child in value.values():
                walk(child, service)
        elif isinstance(value, list):
            for child in value:
                walk(child, service)

    walk(document)
    roots = [
        span
        for span, service in records
        if service == root_service
        and identifier(cast("str", span["spanId"])) == parent_id
        and span["name"] == root_name
    ]
    children = [
        span
        for span, service in records
        if service == target_service
        and span["name"] == target_name
        and span.get("parentSpanId")
        and identifier(cast("str", span["parentSpanId"])) == parent_id
        and (not require_server_kind or span.get("kind") in SERVER_SPAN_KINDS)
    ]
    private_found = "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED" in json.dumps(document)
    unique = len({identifier(cast("str", span["spanId"])) for span, _ in records}) == len(records)
    valid = len(roots) == 1 and bool(children) and unique and not private_found
    report: _Report = {
        "success": valid,
        "traceId": trace_id,
        "parentSpanId": parent_id,
        "spanCount": len(records),
        "serviceNames": sorted({service for _, service in records if service}),
        "productionNativeChildSpanNames": sorted({cast("str", span["name"]) for span in children}),
        "nativeRequestSpanKinds": sorted({str(span.get("kind")) for span in children}),
        "productionNativeRequestTracingVerified": valid,
        "crossProcessW3cParentChildVerified": valid,
        "syntheticPromptFoundInBackend": private_found,
        "allApplicationSdkCoverageComplete": False,
        "successfulHttpInferenceMustBeProvenSeparately": True,
        "ingressSpansUsedAsInternalSdkProof": False,
    }
    return report


def summarize_production_vllm(document: object, trace_id: str, parent_id: str) -> _Report:
    """Summarize a production vLLM native-request trace."""
    report = summarize_native_production(document, trace_id, parent_id)
    report["productionVllmNativeRequestTracingVerified"] = report["success"]
    return report


def summarize_production_open_webui(document: object, trace_id: str, parent_id: str) -> _Report:
    """Summarize a production Open WebUI FastAPI server-span trace."""
    report = summarize_native_production(
        document,
        trace_id,
        parent_id,
        "homelab-live-open-webui-probe",
        "homelab.synthetic.production-open-webui-request",
        "open-webui",
        "GET /api/version",
        require_server_kind=True,
    )
    report.update(
        productionOpenWebuiFastapiSdkPathVerified=report["success"],
        productionOpenWebuiInferencePathVerified=False,
    )
    return report


def fetch_trace(trace_id: str) -> dict[str, object]:
    """Fetch only an exact trace ID over verified native client TLS."""
    if os.geteuid() != 0 or not re.fullmatch("[0-9a-f]{32}", trace_id):
        msg = "Protected valid trace ID required"
        raise ValueError(msg)
    tls = Path("/var/lib/homelab-otel/tls")
    context = ssl.create_default_context(cafile=str(tls / "ca.crt"))
    context.load_cert_chain(str(tls / "client.crt"), str(tls / "client.key"))
    request = urllib.request.Request(
        "https://otel-tempo.cattle-monitoring-system.svc.cluster.local:3200/api/traces/" + trace_id,
        headers={"Accept": "application/json"},
    )
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )
    with opener.open(request, timeout=20) as response:
        body = response.read(8 * 1024**2 + 1)
    if len(body) > 8 * 1024**2:
        msg = "SDK canary trace exceeds bounded inspection budget"
        raise ValueError(msg)
    return cast("dict[str, object]", json.loads(body))


def run(
    trace_id: str,
    parent_id: str,
    output: Path,
    *,
    production_litellm: bool = False,
    vllm_canary: bool = False,
    production_vllm: bool = False,
    open_webui_canary: bool = False,
    production_open_webui: bool = False,
    production_litellm_inference: bool = False,
) -> None:
    """Fetch one protected SDK trace over mTLS and write its bounded verification report."""
    os.umask(0o077)
    if (
        os.geteuid() != 0
        or not re.fullmatch("[0-9a-f]{32}", trace_id)
        or not re.fullmatch("[0-9a-f]{16}", parent_id)
    ):
        msg = "Protected valid SDK canary identity required"
        raise ValueError(msg)
    output.mkdir(mode=0o700)
    document = fetch_trace(trace_id)
    (output / "trace-private.json").write_text(json.dumps(document))
    report: _Report
    if production_litellm_inference:
        report = summarize_production_litellm(document, trace_id, parent_id, inference=True)
    elif production_open_webui:
        report = summarize_production_open_webui(document, trace_id, parent_id)
    elif production_vllm:
        report = summarize_production_vllm(document, trace_id, parent_id)
    elif production_litellm:
        report = summarize_production_litellm(document, trace_id, parent_id)
    elif open_webui_canary:
        report = summarize(
            document,
            trace_id,
            parent_id,
            "homelab-open-webui-sdk-canary",
            "homelab.synthetic.open-webui-validation",
            "POST /synthetic",
        )
        report.update(
            {
                "productionOpenWebuiSdkCoverageVerified": False,
                "isolatedNativeSetupOnly": True,
                "realInferenceRequests": 0,
            }
        )
    elif vllm_canary:
        report = summarize(
            document,
            trace_id,
            parent_id,
            "homelab-vllm-sdk-canary",
            "homelab.synthetic.vllm-validation",
            "llm_request",
        )
        report.update(
            {
                "mockProviderOnly": False,
                "syntheticRequestStateOnly": True,
                "productionVllmSdkCoverageVerified": False,
                "gpuEngineStarted": False,
            }
        )
    else:
        report = summarize(document, trace_id, parent_id)
    (output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    sys.stdout.write(json.dumps(report) + "\n")
    if not report["success"]:
        msg = "Internal SDK child or negative privacy proof did not pass"
        raise ValueError(msg)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace-id", required=True)
    parser.add_argument("--parent-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--production-litellm", action="store_true")
    modes.add_argument("--production-litellm-inference", action="store_true")
    modes.add_argument("--vllm-canary", action="store_true")
    modes.add_argument("--production-vllm", action="store_true")
    modes.add_argument("--open-webui-canary", action="store_true")
    modes.add_argument("--production-open-webui", action="store_true")
    args = parser.parse_args()
    run(
        args.trace_id,
        args.parent_id,
        args.output,
        production_litellm=args.production_litellm,
        vllm_canary=args.vllm_canary,
        production_vllm=args.production_vllm,
        open_webui_canary=args.open_webui_canary,
        production_open_webui=args.production_open_webui,
        production_litellm_inference=args.production_litellm_inference,
    )
