"""Read-only per-pod native metric/log delivery counts, never fetches log bodies.

Preferred: from an authorized operator shell, with the current Ready Grafana pod,
pipe this file to the interpreter in the grafana-sc-datasources container, using
the -I -B interpreter flags and the --grafana-sidecar and --pod POD arguments.

Host diagnostic only: Thanos isolation does not guarantee access from socrat-0.
Use the qualified unit-private resolver, not the host resolver, by running the
pinned interpreter in a collect-and-wait systemd-run unit that BindReadOnlyPaths
the native agent resolver file onto /etc/resolv.conf.

Constant semantics: METRICS and LOGS are the only two query endpoints this reader
ever contacts, and both are qualified in-cluster Service names. THANOS_REFUSALS
bounds the host-reader retry budget on Thanos connection refusals; the sidecar
reader never retries. MEMFD_NAME labels the in-memory TLS material so it never
reaches a filesystem. QUERY_TIMEOUT_SECONDS bounds every request.
"""

import argparse
import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path
from typing import IO, TYPE_CHECKING, Final, cast, override

if TYPE_CHECKING:
    from collections.abc import Callable

APPLICATIONS: Final = ("litellm", "vllm")
METRICS: Final = "http://thanos-query.cattle-monitoring-system.svc.cluster.local:9090/api/v1/query?"
LOGS: Final = "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100/loki/api/v1/query?"
MEMFD_NAME: Final = "loki-tls"
QUERY_TIMEOUT_SECONDS: Final = 4
THANOS_REFUSALS: Final = 2
THANOS_RETRY_STEP_SECONDS: Final = 0.25
TARGET_UP_VALUE: Final = 1.0
POD_IDENTITY_FAILURE: Final = "Expected one exact allowlisted application SDK pod identity"
QUERY_FAILURE: Final = "Native query failed or returned partial/warning evidence"
PROVISIONED_IDENTITY_FAILURE: Final = "unexpected Loki identity"
SIDECAR_IDENTITY_FAILURE: Final = "Cannot verify provisioned Loki mTLS identity"
SIDECAR_PROVISIONING_PATH: Final = "/etc/grafana/provisioning/datasources/otel-datasources.yaml"
HOST_TLS_ROOT: Final = "/var/lib/homelab-otel/tls"
LOKI_DATASOURCE_UID: Final = "loki"
CLIENT_CERT_FIELDS: Final = ("tlsClientCert", "tlsClientKey")
CANARY_MARKER: Final = "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED"
LOG_WINDOW: Final = "[10m]"
CANARY_WINDOW: Final = "[2h]"
NAMESPACE_SELECTOR: Final = '{k8s_namespace_name="llm"}'
POD_LABEL: Final = "k8s_pod_name="
CONTAINER_LABEL: Final = "k8s_container_name="
QUOTE: Final = chr(34)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never take an authenticated query outside its selected Service."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> None:
        """Refuse the redirect so the query never leaves the selected Service."""


def _memfd_create(name: str, flags: int) -> int:
    """Open an anonymous in-memory descriptor on the Linux sidecar host.

    memfd_create is a guarded optional syscall, reached through cast(getattr(...))
    so a kernel without it fails at the call rather than at import, exactly like the
    tools/private_api_dns/source_guard.py precedent this reader mirrors.
    """
    return cast("Callable[[str, int], int]", getattr(os, "memfd_create"))(name, flags)


def _provisioned_source() -> dict[str, dict[str, object]]:
    """Return the single Loki provisioning entry, rejecting every unsafe identity."""
    import yaml

    sources = yaml.safe_load(Path(SIDECAR_PROVISIONING_PATH).read_text())["datasources"]
    (source,) = [item for item in sources if item.get("uid") == LOKI_DATASOURCE_UID]
    options = source["jsonData"]
    if (
        source["url"] != LOGS.partition("/loki/")[0]
        or options.get("tlsSkipVerify") is not False
        or options.get("tlsAuth") is not True
        or options.get("tlsAuthWithCACert") is not True
    ):
        raise ValueError(PROVISIONED_IDENTITY_FAILURE)
    return cast("dict[str, dict[str, object]]", source)


def sidecar_context() -> ssl.SSLContext:
    """Use only the verified Loki datasource in memory inside its existing pod."""
    import yaml

    try:
        source = _provisioned_source()
        secrets = source["secureJsonData"]
        context = ssl.create_default_context(cadata=cast("str", secrets["tlsCACert"]))
        with ExitStack() as stack:
            files = []
            for field in CLIENT_CERT_FIELDS:
                descriptor = _memfd_create(MEMFD_NAME, 0)
                stack.callback(os.close, descriptor)
                with os.fdopen(descriptor, "wb", closefd=False) as handle:
                    handle.write(cast("str", secrets[field]).encode())
                files.append(f"/proc/self/fd/{descriptor}")
            context.load_cert_chain(files[0], files[1])
    except (yaml.YAMLError, KeyError, TypeError, AttributeError, OSError, ValueError):
        msg = SIDECAR_IDENTITY_FAILURE
        raise ValueError(msg) from None
    else:
        return context


def _selector(pod: str, application: str) -> str:
    """Scope one log selector to the exact pod and container pair being verified."""
    return (
        NAMESPACE_SELECTOR
        + " | "
        + POD_LABEL
        + chr(34)
        + pod
        + chr(34)
        + " | "
        + CONTAINER_LABEL
        + chr(34)
        + application
        + chr(34)
    )


def _sample_values(rows: list[dict[str, object]]) -> list[float]:
    """Read the sample value of every result row, never its labels or bodies."""
    return [float(cast("list[str]", point["value"])[1]) for point in rows]


def run(pod: str, application: str = "litellm", *, grafana_sidecar: bool = False) -> None:
    """Count delivered native telemetry for one allowlisted pod without reading bodies."""
    guard = re.compile(rf"{re.escape(application)}-[a-z0-9-]+")
    if application not in APPLICATIONS or not guard.fullmatch(pod):
        raise ValueError(POD_IDENTITY_FAILURE)
    if grafana_sidecar:
        context = sidecar_context()
    else:
        root = Path(HOST_TLS_ROOT)
        context = ssl.create_default_context(cafile=str(root / "ca.crt"))
        context.load_cert_chain(str(root / "client.crt"), str(root / "client.key"))

    refusals = 0

    def get(url: str, tls: ssl.SSLContext | None = None) -> list[dict[str, object]]:
        """Query one native telemetry endpoint and return its result rows."""
        nonlocal refusals
        opener = urllib.request.build_opener(
            NoRedirect(),
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=tls),
        )
        payload: object = None
        while True:
            try:
                with opener.open(url, timeout=QUERY_TIMEOUT_SECONDS) as response:
                    payload = json.load(response)
                break
            except urllib.error.URLError as exc:
                if (
                    grafana_sidecar
                    or not url.startswith(METRICS)
                    or not isinstance(exc.reason, ConnectionRefusedError)
                    or refusals >= THANOS_REFUSALS
                ):
                    raise
                refusals += 1
                time.sleep(THANOS_RETRY_STEP_SECONDS * refusals)
        if (
            not isinstance(payload, dict)
            or payload.get("status") != "success"
            or payload.get("warnings")
        ):
            raise ValueError(QUERY_FAILURE)
        data = cast("dict[str, object]", payload["data"])
        return cast("list[dict[str, object]]", data["result"])

    def loki(query: str) -> list[dict[str, object]]:
        """Send one Loki query whose selector already names the pod and container."""
        return get(LOGS + urllib.parse.urlencode({"query": query}), context)

    metrics = get(
        METRICS
        + urllib.parse.urlencode(
            {
                "query": 'up{namespace="llm",pod="' + pod + '"}',
                "partial_response": "false",
            }
        )
    )
    selector = _selector(pod, application)
    count = sum(_sample_values(loki(f"sum(count_over_time({selector} {LOG_WINDOW}))")))
    ready = bool(metrics) and all(value == TARGET_UP_VALUE for value in _sample_values(metrics))
    report: dict[str, object] = {
        "success": ready and count > 0,
        "pod": pod,
        "reader": "grafana-sidecar" if grafana_sidecar else "host",
        "nativeMetricTargets": len(metrics),
        "thanosConnectionRefusalsBeforeSuccess": refusals,
        "allSelectedTargetsUp": ready,
        "individualPodContainerLogEntriesLast10m": count,
        "logBodiesFetchedOrSaved": False,
        "allApplicationLogCoverageComplete": False,
    }
    canary = f'sum(count_over_time({selector} |= "{CANARY_MARKER}" {CANARY_WINDOW}))'
    private_count = sum(_sample_values(loki(canary)))
    report["syntheticPromptLogEntriesLast2h"] = private_count
    report["syntheticPromptAbsentFromApplicationLogs"] = private_count == 0
    report["success"] = bool(report["success"]) and private_count == 0
    sys.stdout.write(json.dumps(report) + "\n")
    if not report["success"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pod", required=True)
    parser.add_argument("--application", choices=APPLICATIONS, default="litellm")
    parser.add_argument("--grafana-sidecar", action="store_true")
    args = parser.parse_args()
    run(args.pod, args.application, grafana_sidecar=args.grafana_sidecar)
