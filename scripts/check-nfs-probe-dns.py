"""Check scheduled NFS DNS probes without sending traffic to the storage server."""

import argparse
import json
import subprocess
import sys
import time
from urllib.parse import urlencode

MAX_SAMPLE_AGE_SECONDS = 30
EXPECTED_EXPORTERS = 2
NS = "cattle-monitoring-system"
TARGET = "nfs-server.storage.svc.cluster.local:2049"
LEGACY_TARGET = "192.168.0.23:2049"
SELECTOR = 'probe_success{job="service-probes",service_id="nfs"}'


def kube(*args):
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
    return json.loads(subprocess.check_output(command, timeout=12))


def query(expression, instant):
    """Evaluate both expressions at the same Prometheus instant."""
    params = urlencode({"query": expression, "time": instant})
    path = f"/api/v1/namespaces/{NS}/services/http:kube-prometheus-stack-prometheus:9090/proxy"
    result = kube("get", "--raw", f"{path}/api/v1/query?{params}")
    if result["status"] != "success" or result.get("warnings"):
        raise ValueError("incomplete Prometheus response")
    return result["data"]["result"]


def key(row):
    """Keep every distinguishing label except the metric name."""
    return tuple(sorted((k, v) for k, v in row["metric"].items() if k != "__name__"))


def main(target=TARGET):
    """Require both current exporter pods to report only fresh successful samples on the selected instance."""
    pods = kube("get", "pods", "-l", "app=monitoring-service-probes", "-o", "json")[
        "items"
    ]
    ready = {
        p["metadata"]["name"]
        for p in pods
        if not p["metadata"].get("deletionTimestamp")
        and any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in p["status"].get("conditions", [])
        )
    }
    now = time.time()
    stamps = {
        key(r): float(r["value"][1]) for r in query(f"timestamp({SELECTOR})", now)
    }
    fresh = [r for r in query(SELECTOR, now) if 0 <= now - stamps.get(key(r), 0) <= MAX_SAMPLE_AGE_SECONDS]
    good = {
        r["metric"].get("pod")
        for r in fresh
        if r["metric"].get("instance") == target and float(r["value"][1]) == 1
    }
    passed = len(ready) == len(fresh) == EXPECTED_EXPORTERS and good == ready
    print(
        f"ready_pods={len(ready)} fresh_samples={len(fresh)} instance={target} successful_matching_pods={len(good)} accepted={passed}"
    )
    return 0 if passed else 1


def cli(target=TARGET):
    """Keep an unavailable observation path distinct from a measured rejection."""
    try:
        return main(target)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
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
    sys.exit(cli(LEGACY_TARGET if parser.parse_args().legacy_baseline else TARGET))
