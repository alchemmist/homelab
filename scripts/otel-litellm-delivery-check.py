"""Read-only per-pod native metric/log delivery counts, never fetches log bodies.

On socrat-0 use the qualified unit-private resolver, not the host resolver:
  sudo systemd-run --quiet --collect --wait --pipe \
    -p BindReadOnlyPaths=/etc/homelab-otel/native-agent-resolv.conf:/etc/resolv.conf \
    /usr/bin/python3 -I -B - --pod POD < scripts/otel-litellm-delivery-check.py
"""

import argparse
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import cast

APPLICATIONS = ("litellm", "vllm")
METRICS = (
    "http://thanos-query.cattle-monitoring-system.svc.cluster.local:9090/api/v1/query?"
)
LOGS = "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100/loki/api/v1/query?"


def run(pod: str, application: str = "litellm") -> None:
    """Count delivered native telemetry for one allowlisted pod without reading bodies."""
    if application not in APPLICATIONS or not re.fullmatch(
        application + r"-[a-z0-9-]+", pod
    ):
        message = "Expected one exact allowlisted application SDK pod identity"
        raise ValueError(message)
    root = Path("/var/lib/homelab-otel/tls")
    context = ssl.create_default_context(cafile=str(root / "ca.crt"))
    context.load_cert_chain(str(root / "client.crt"), str(root / "client.key"))

    refusals = 0

    def get(url: str, tls: ssl.SSLContext | None = None) -> list[dict[str, object]]:
        """Query one native telemetry endpoint and return its result rows."""
        nonlocal refusals
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=tls)
        )
        while True:
            try:
                with opener.open(url, timeout=4) as response:
                    result: dict[str, object] = json.load(response)
                break
            except urllib.error.URLError as exc:
                if (
                    not url.startswith(METRICS)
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
    args = parser.parse_args()
    run(args.pod, args.application)
