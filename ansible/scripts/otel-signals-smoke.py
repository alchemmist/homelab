"""Isolated smoke test for the telemetry signals collector and exporters."""

import argparse
import hashlib
import json
import os
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

SERVICE = "otel-isolated-signal-smoke"
SENSITIVE_FIXTURE = "synthetic-sensitive-value"
HTTP_OK = 200
NORMAL_TRACE_MIN = 5
NORMAL_TRACE_MAX = 45


def view(target: object) -> dict[str, object]:
    """Narrow an untrusted JSON payload or refuse it as unusable."""
    if not isinstance(target, dict):
        unusable = "isolated backend returned a non-object JSON payload"
        raise TypeError(unusable)
    return target


def entries(target: object) -> list[object]:
    """Narrow an untrusted JSON array or refuse it as unusable."""
    if not isinstance(target, list):
        unusable = "isolated backend returned a non-array JSON payload"
        raise TypeError(unusable)
    return target


def request(
    context: ssl.SSLContext, port: int, path: str, document: object | None = None
) -> dict[str, object]:
    """POST or GET the isolated backend and return its JSON object reply."""
    data = json.dumps(document).encode() if document is not None else None
    req = urllib.request.Request(
        "https://127.0.0.1:" + str(port) + path,
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, context=context, timeout=10) as response:
        body = response.read()
    return view(json.loads(body)) if body else {}


def attribute(key: str, value: str) -> dict[str, object]:
    """Build one string OTLP attribute pair."""
    return {"key": key, "value": {"stringValue": value}}


def trace_fixtures(now: int) -> tuple[dict[str, object], dict[str, set[str]]]:
    """Build the synthetic span corpus and its expected identity groups."""
    spans: list[object] = []
    groups: dict[str, set[str]] = {}
    for category, count in [
        ("error", 8),
        ("http5xx", 8),
        ("legacy5xx", 8),
        ("slow", 8),
        ("normal", 200),
    ]:
        groups[category] = set()
        for index in range(count):
            identity = hashlib.sha256((category + "-" + str(index)).encode()).hexdigest()
            groups[category].add(identity[:32])
            attrs = [
                attribute("authorization", SENSITIVE_FIXTURE),
                attribute("gen_ai.input.messages", SENSITIVE_FIXTURE),
                attribute("url.full", "https://fixture.invalid/path?token=" + SENSITIVE_FIXTURE),
            ]
            if category in {"http5xx", "legacy5xx"}:
                key = "http.response.status_code" if category == "http5xx" else "http.status_code"
                attrs.append({"key": key, "value": {"intValue": "503"}})
            spans.append(
                {
                    "traceId": identity[:32],
                    "spanId": identity[32:48],
                    "name": "synthetic-" + category,
                    "kind": 2,
                    "startTimeUnixNano": str(
                        now - (3_000_000_000 if category == "slow" else 100_000_000)
                    ),
                    "endTimeUnixNano": str(now),
                    "attributes": attrs,
                    "status": {
                        "code": 2 if category == "error" else 1,
                        "message": SENSITIVE_FIXTURE,
                    },
                    "events": [
                        {
                            "timeUnixNano": str(now),
                            "name": "synthetic-event",
                            "attributes": [attribute("password", SENSITIVE_FIXTURE)],
                        }
                    ],
                }
            )
    body: dict[str, object] = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        attribute("service.name", SERVICE),
                        attribute("token", SENSITIVE_FIXTURE),
                    ]
                },
                "scopeSpans": [{"scope": {"name": "homelab.synthetic.acceptance"}, "spans": spans}],
            }
        ]
    }
    return body, groups


def logs_fixture(now: int) -> dict[str, object]:
    """Build the synthetic log corpus with the historical boundary fixtures."""
    return {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        attribute("service.name", SERVICE),
                        attribute("authorization", SENSITIVE_FIXTURE),
                    ]
                },
                "scopeLogs": [
                    {
                        "scope": {"name": "homelab.synthetic.acceptance"},
                        "logRecords": [
                            {
                                "timeUnixNano": str(now),
                                "body": {
                                    "stringValue": "fresh-fixture password=" + SENSITIVE_FIXTURE
                                },
                                "attributes": [attribute("token", SENSITIVE_FIXTURE)],
                            },
                            {
                                "timeUnixNano": "0",
                                "body": {"stringValue": "forbidden-time-zero"},
                            },
                            {
                                "timeUnixNano": str(now - 3600 * 10**9),
                                "body": {"stringValue": "forbidden-history"},
                            },
                        ],
                    }
                ],
            }
        ]
    }


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def fail(message: str) -> None:
    """Abort the synthetic smoke run with RuntimeError."""
    raise RuntimeError(message)


def start_signal_components(
    args: argparse.Namespace,
    configs: dict[str, object],
    environment: dict[str, str],
    logs: list[IO[str]],
    children: list[subprocess.Popen[bytes]],
) -> list[subprocess.Popen[bytes]]:
    """Start the four private smoke components; return Popen handles."""
    for name in ["loki", "tempo", "trace-gateway", "cluster"]:
        path = args.workspace / (name + ".json")
        path.write_text(json.dumps(configs[name]))
        if name in {"cluster", "trace-gateway"}:
            command = [str(args.binaries / "otelcol-contrib"), "--config=" + str(path)]
        else:
            command = [
                str(args.binaries / name),
                "-config.file=" + str(path),
                "-config.expand-env=true",
            ]
        log = (args.workspace / (name + ".log")).open("x")
        logs.append(log)
        children.append(
            subprocess.Popen(
                command,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        )
    return children


def await_backend_readiness(
    children: list[subprocess.Popen[bytes]], context: ssl.SSLContext
) -> None:
    """Block until the private backends are ready or a component stops."""
    deadline = time.monotonic() + 80
    while True:
        if any(child.poll() is not None for child in children):
            fail("Native signal component stopped; inspect private run logs")
        try:
            for port in [3100, 3200]:
                with urllib.request.urlopen(
                    "https://127.0.0.1:" + str(port) + "/ready",
                    context=context,
                    timeout=3,
                ) as response:
                    require(response.status == HTTP_OK, "Backend not ready")
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                fail("Native signal backend readiness timed out")
        else:
            return
        time.sleep(1)


def verify_client_certificate_enforced(unauthenticated: ssl.SSLContext) -> None:
    """Require both private backends to refuse requests without client certs."""
    for port in [3100, 3200]:
        try:
            with urllib.request.urlopen(
                "https://127.0.0.1:" + str(port) + "/ready",
                context=unauthenticated,
                timeout=5,
            ):
                pass
        except (ssl.SSLError, ConnectionResetError):
            continue
        except urllib.error.URLError as error:
            if isinstance(error.reason, ssl.SSLError):
                continue
            raise
        msg = "Backend unexpectedly accepted a client without a certificate"
        raise ValueError(msg)


def run(args: argparse.Namespace) -> dict[str, object]:
    """Run the isolated smoke acceptance pass and return its result object."""
    require(
        Path("/proc/self/ns/net").readlink() != Path("/proc/1/ns/net").readlink(),
        "Signal smoke requires an isolated loopback-only network namespace",
    )
    args.workspace.mkdir(mode=0o700, exist_ok=False)
    configs: dict[str, object] = {
        name: json.loads((args.config / (name + ".json")).read_text())
        for name in ["cluster", "trace-gateway", "loki", "tempo"]
    }
    cluster = view(configs["cluster"])
    otlp = view(view(cluster["receivers"])["otlp"])
    cluster["receivers"] = {"otlp": {"protocols": {"http": view(view(otlp["protocols"])["http"])}}}
    service = view(cluster["service"])
    service["pipelines"] = {k: v for k, v in view(service["pipelines"]).items() if k != "metrics"}
    service["telemetry"] = {"metrics": {"level": "none"}}
    cluster["extensions"] = {
        k: v for k, v in view(cluster["extensions"]).items() if k != "health_check"
    }
    service["extensions"] = ["file_storage"]
    cluster["exporters"] = {
        k: v for k, v in view(cluster["exporters"]).items() if k != "otlp_http/metrics"
    }
    view(view(view(cluster["receivers"])["otlp"])["protocols"])["http"] = {
        **view(view(view(view(cluster["receivers"])["otlp"])["protocols"])["http"]),
        "endpoint": "127.0.0.1:4318",
    }
    gateway = view(configs["trace-gateway"])
    gateway_receivers = view(view(gateway["receivers"])["otlp"])
    view(gateway_receivers["protocols"])["grpc"] = {
        **view(view(gateway_receivers["protocols"])["grpc"]),
        "endpoint": "127.0.0.1:14317",
    }
    view(gateway["service"])["telemetry"] = {"metrics": {"level": "none"}}
    tempo = view(configs["tempo"])
    tempo_receivers = view(view(view(tempo["distributor"])["receivers"])["otlp"])
    view(tempo_receivers["protocols"])["grpc"] = {
        **view(view(tempo_receivers["protocols"])["grpc"]),
        "endpoint": "127.0.0.1:24317",
    }
    view(tempo["memberlist"])["advertise_addr"] = "127.0.0.1"
    boundary = time.time_ns() - 1_000_000_000
    environment = {
        **os.environ,
        "OTEL_BIND_IP": "127.0.0.1",
        "OTEL_TLS_DIR": str(args.tls),
        "OTEL_STORAGE_DIR": str(args.workspace / "state"),
        "OTEL_LOG_INGESTION_START_NS": str(boundary),
        "OTEL_LOKI_ENDPOINT": "https://127.0.0.1:3100/otlp",
        "OTEL_TRACE_GATEWAY_ENDPOINT": "127.0.0.1:14317",
        "OTEL_TEMPO_ENDPOINT": "127.0.0.1:24317",
    }
    children: list[subprocess.Popen[bytes]] = []
    logs: list[IO[str]] = []
    context = ssl.create_default_context(cafile=str(args.tls / "ca.crt"))
    context.load_cert_chain(str(args.tls / "client.crt"), str(args.tls / "client.key"))
    try:
        start_signal_components(args, configs, environment, logs, children)
        started = time.monotonic()
        await_backend_readiness(children, context)
        now = time.time_ns()
        traces, groups = trace_fixtures(now)
        request(context, 4318, "/v1/logs", logs_fixture(now))
        request(context, 4318, "/v1/traces", traces)
        selector = urllib.parse.urlencode(
            {
                "query": '{service_name="' + SERVICE + '"}',
                "start": str(boundary),
                "end": str(now + 300 * 10**9),
                "limit": 100,
            }
        )
        search = urllib.parse.urlencode(
            {
                "tags": "service.name=" + SERVICE,
                "limit": 1000,
                "start": str(now // 10**9 - 60),
                "end": str(now // 10**9 + 300),
            }
        )
        deadline = time.monotonic() + 90
        ids = set()
        while True:
            if any(child.poll() is not None for child in children):
                fail("Native signal component stopped during delivery")
            loki = request(context, 3100, "/loki/api/v1/query_range?" + selector)
            data = request(context, 3200, "/api/search?" + search)
            ids = {
                trace_id.lower().zfill(32)
                for raw_trace in entries(data.get("traces", []))
                if isinstance(trace_id := view(raw_trace)["traceID"], str)
            }
            mandatory = set.union(
                *(groups[key] for key in ["error", "http5xx", "legacy5xx", "slow"])
            )
            if view(loki.get("data", {})).get("result") and mandatory <= ids:
                break
            if time.monotonic() >= deadline:
                fail("Native log delivery or mandatory tail sampling timed out")
            time.sleep(2)
        serialized = json.dumps(loki)
        require(
            all(
                [
                    SENSITIVE_FIXTURE not in serialized,
                    "forbidden-history" not in serialized,
                    "forbidden-time-zero" not in serialized,
                    "fresh-fixture" in serialized,
                ]
            ),
            "Loki privacy or historical boundary failed",
        )
        normal = len(groups["normal"] & ids)
        require(
            NORMAL_TRACE_MIN <= normal <= NORMAL_TRACE_MAX,
            "Normal trace sampling is outside the synthetic acceptance range",
        )
        for identity in sorted(mandatory):
            body = request(context, 3200, "/api/traces/" + identity)
            require(
                SENSITIVE_FIXTURE not in json.dumps(body),
                "Trace attribute/event/resource privacy failed",
            )
        unauthenticated = ssl.create_default_context(cafile=str(args.tls / "ca.crt"))
        verify_client_certificate_enforced(unauthenticated)
        result = {
            "schemaVersion": 1,
            "observedAt": datetime.now(UTC).isoformat(),
            "productionModified": False,
            "productionDeployed": False,
            "syntheticFixturesOnly": True,
            "separateNetworkNamespace": True,
            "nativeLokiOTLPDeliveryVerified": True,
            "nativeTempoOTLPDeliveryVerified": True,
            "logPrivacyAndBoundaryVerified": True,
            "traceAttributeEventResourcePrivacyVerified": True,
            "backendClientCertificateRequired": True,
            "mandatoryTraceCount": len(mandatory),
            "mandatoryTracesRetained": len(mandatory & ids),
            "normalTraceCount": len(groups["normal"]),
            "normalTracesRetained": normal,
            "tailDecisionWaitSeconds": 30,
            "elapsedSeconds": round(time.monotonic() - started, 3),
            "productionTraceRateAndRetentionCapacityVerified": False,
            "readyForCutover": False,
        }
        (args.workspace / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        return result
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
        for log in logs:
            log.close()


def main() -> None:
    """Run the reviewed isolated smoke entrypoint and report the exit verdict."""
    parser = argparse.ArgumentParser()
    for name in ["binaries", "config", "tls", "workspace"]:
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(run(args), indent=2))
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        msg = "Isolated signal smoke failed; inspect private root-owned run logs"
        raise SystemExit(msg) from None


if __name__ == "__main__":
    main()
