"""Read scheduled NFS or socrat-0 gateway probe results without contacting targets."""

import argparse
import json
import subprocess
import sys
import time
from typing import TypedDict, cast
from urllib.parse import urlencode

MAX_SAMPLE_AGE_SECONDS = 30
EXPECTED_EXPORTERS = 2
NS = "cattle-monitoring-system"
TARGET = "nfs-server.storage.svc.cluster.local:2049"
LEGACY_TARGET = "192.168.0.23:2049"
SELECTOR = 'probe_success{job="service-probes",service_id="nfs"}'


GATEWAY = "http://private-gateway-health-socrat-0.syncthing.svc.cluster.local:18444/healthz"
GATEWAY_IP = "http://10.250.0.1:18444/healthz"
GATEWAY_SELECTOR = 'probe_success{job="service-probes",service_id="syncthing-0"}'


class Sample(TypedDict):
    """One instant-vector result with its original label set."""

    metric: dict[str, str]
    value: tuple[float, str]


class Pod(TypedDict):
    """Pod fields relevant to deletion and readiness."""

    metadata: dict[str, str]
    status: dict[str, list[dict[str, str]]]


def kube(*args: str) -> dict[str, object]:
    """Return bounded read-only kubectl output as JSON."""
    command = [
        "kubectl",
        "--context",
        "Socrat",
        "--request-timeout=8s",
        "-n",
        NS,
        *args,
    ]
    result: object = json.loads(subprocess.check_output(command, timeout=12))
    if not isinstance(result, dict):
        message = "expected a Kubernetes JSON object"
        raise TypeError(message)
    return result


def query(expression: str, instant: float) -> list[Sample]:
    """Evaluate both expressions at the same Prometheus instant."""
    params = urlencode({"query": expression, "time": instant})
    path = f"/api/v1/namespaces/{NS}/services/http:kube-prometheus-stack-prometheus:9090/proxy"
    result = kube("get", "--raw", f"{path}/api/v1/query?{params}")
    if result["status"] != "success" or result.get("warnings"):
        message = "incomplete Prometheus response"
        raise ValueError(message)
    return cast("dict[str, list[Sample]]", result["data"])["result"]


def key(row: Sample) -> tuple[tuple[str, str], ...]:
    """Keep every distinguishing label except the metric name."""
    return tuple(sorted((k, v) for k, v in row["metric"].items() if k != "__name__"))


def main(target: str = TARGET) -> int:
    """Require fresh successful samples from both current pods on the selected instance."""
    pods = cast(
        "list[Pod]",
        kube("get", "pods", "-l", "app=monitoring-service-probes", "-o", "json")["items"],
    )
    ready = {
        p["metadata"]["name"]
        for p in pods
        if not p["metadata"].get("deletionTimestamp")
        and any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in p["status"].get("conditions", [])
        )
    }
    gateway = target in (GATEWAY, GATEWAY_IP)
    selector = GATEWAY_SELECTOR if gateway else SELECTOR
    now = time.time()
    stamps = {key(r): float(r["value"][1]) for r in query(f"timestamp({selector})", now)}
    fresh = [
        r
        for r in query(selector, now)
        if 0 <= now - stamps.get(key(r), 0) <= MAX_SAMPLE_AGE_SECONDS
    ]
    good = {
        r["metric"].get("pod")
        for r in fresh
        if r["metric"].get("instance") == target
        and float(r["value"][1]) == 1
        and (
            not gateway
            or (r["metric"].get("node"), r["metric"].get("service_group"))
            == ("socrat-0", "syncthing")
        )
    }
    passed = len(ready) == len(fresh) == EXPECTED_EXPORTERS and good == ready
    print(
        f"ready_pods={len(ready)} fresh_samples={len(fresh)} instance={target} "
        f"successful_matching_pods={len(good)} accepted={passed}"
    )
    return 0 if passed else 1


def cli(target: str = TARGET) -> int:
    """Keep an unavailable observation path distinct from a measured rejection."""
    try:
        return main(target)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
        print(
            f"probe_status=unknown observation_error={type(exc).__name__}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--legacy-baseline",
        action="store_true",
        help="Check the original IP before cutover or after rollback; never accepts DNS migration.",
    )
    parser.add_argument(
        "--gateway",
        action="store_true",
        help="Check the gateway listener, not Syncthing device health",
    )
    args = parser.parse_args()
    dns, legacy = (GATEWAY, GATEWAY_IP) if args.gateway else (TARGET, LEGACY_TARGET)
    sys.exit(cli(legacy if args.legacy_baseline else dns))
