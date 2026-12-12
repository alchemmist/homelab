"""Read-only per-pod native metric/log delivery counts, never fetches log bodies.

Preferred: from an authorized operator shell, with the current Ready Grafana pod:
  kubectl --context Socrat -n cattle-monitoring-system exec -i GRAFANA_POD \
    -c grafana-sc-datasources -- python -I -B - --grafana-sidecar --pod POD \
    < scripts/otel-litellm-delivery-check.py

Host diagnostic only: Thanos isolation does not guarantee access from socrat-0.
Use the qualified unit-private resolver, not the host resolver:
  sudo systemd-run --quiet --collect --wait --pipe \
    -p BindReadOnlyPaths=/etc/homelab-otel/native-agent-resolv.conf:/etc/resolv.conf \
    /usr/bin/python3 -I -B - --pod POD < scripts/otel-litellm-delivery-check.py
"""

import argparse
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path
from typing import cast

APPLICATIONS = ("litellm", "vllm")
METRICS = (
    "http://thanos-query.cattle-monitoring-system.svc.cluster.local:9090/api/v1/query?"
)
LOGS = "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100/loki/api/v1/query?"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never take an authenticated query outside its selected Service."""

    def redirect_request(self, *args, **kwargs):
        return None


def sidecar_context() -> ssl.SSLContext:
    """Use only the verified Loki datasource in memory inside its existing pod."""
    import yaml

    path = Path("/etc/grafana/provisioning/datasources/otel-datasources.yaml")
    try:
        sources = yaml.safe_load(path.read_text())["datasources"]
        (source,) = [item for item in sources if item.get("uid") == "loki"]
        options = source["jsonData"]
        if (
            source["url"] != LOGS.split("/loki/")[0]
            or options.get("tlsSkipVerify") is not False
            or options.get("tlsAuth") is not True
            or options.get("tlsAuthWithCACert") is not True
        ):
            raise ValueError("unexpected Loki identity")
        secrets = source["secureJsonData"]
        context = ssl.create_default_context(cadata=secrets["tlsCACert"])
        with ExitStack() as stack:
            files = []
            for field in ("tlsClientCert", "tlsClientKey"):
                descriptor = os.memfd_create("loki-tls")
                stack.callback(os.close, descriptor)
                with os.fdopen(descriptor, "wb", closefd=False) as handle:
                    handle.write(secrets[field].encode())
                files.append(f"/proc/self/fd/{descriptor}")
            context.load_cert_chain(files[0], files[1])
        return context
    except (yaml.YAMLError, KeyError, TypeError, AttributeError, OSError, ValueError):
        # YAML parse errors can include excerpts from provisioning data.
        raise ValueError("Cannot verify provisioned Loki mTLS identity") from None


def run(
    pod: str, application: str = "litellm", *, grafana_sidecar: bool = False
) -> None:
    """Count delivered native telemetry for one allowlisted pod without reading bodies."""
    if application not in APPLICATIONS or not re.fullmatch(
        application + r"-[a-z0-9-]+", pod
    ):
        message = "Expected one exact allowlisted application SDK pod identity"
        raise ValueError(message)
    if grafana_sidecar:
        context = sidecar_context()
    else:
        root = Path("/var/lib/homelab-otel/tls")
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
        while True:
            try:
                with opener.open(url, timeout=4) as response:
                    result: dict[str, object] = json.load(response)
                break
            except urllib.error.URLError as exc:
                if (
                    grafana_sidecar
                    or not url.startswith(METRICS)
                    or not isinstance(exc.reason, ConnectionRefusedError)
                    or refusals >= 2
                ):
                    raise
                refusals += 1
                time.sleep(0.25 * refusals)
        if result.get("status") != "success" or result.get("warnings"):
            message = "Native query failed or returned partial/warning evidence"
            raise ValueError(message)
        data = cast("dict[str, object]", result["data"])
        return cast("list[dict[str, object]]", data["result"])

    metrics = get(
        METRICS
        + urllib.parse.urlencode(
            {
                "query": 'up{namespace="llm",pod="' + pod + '"}',
                "partial_response": "false",
            }
        )
    )
    logs = get(
        LOGS
        + urllib.parse.urlencode(
            {
                "query": 'sum(count_over_time({k8s_namespace_name="llm"} | k8s_pod_name="'
                + pod
                + '" | k8s_container_name="'
                + application
                + '" [10m]))'
            }
        ),
        context,
    )
    ready = bool(metrics) and all(
        float(cast("list[str]", point["value"])[1]) == 1 for point in metrics
    )
    count = sum(float(cast("list[str]", point["value"])[1]) for point in logs)
    result = {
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
    private_logs = get(
        LOGS
        + urllib.parse.urlencode(
            {
                "query": 'sum(count_over_time({k8s_namespace_name="llm"} | k8s_pod_name="'
                + pod
                + '" | k8s_container_name="'
                + application
                + '" |= "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED" [2h]))'
            }
        ),
        context,
    )
    private_count = sum(
        float(cast("list[str]", point["value"])[1]) for point in private_logs
    )
    result.update(
        syntheticPromptLogEntriesLast2h=private_count,
        syntheticPromptAbsentFromApplicationLogs=private_count == 0,
    )
    result["success"] = result["success"] and private_count == 0
    print(json.dumps(result))
    if not result["success"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pod", required=True)
    parser.add_argument("--application", choices=APPLICATIONS, default="litellm")
    parser.add_argument("--grafana-sidecar", action="store_true")
    args = parser.parse_args()
    run(args.pod, args.application, grafana_sidecar=args.grafana_sidecar)
