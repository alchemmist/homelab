"""Preview node incident cards from one cluster snapshot, without changing delivery."""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import TypedDict

ALERTS = (
    "/api/v1/namespaces/cattle-monitoring-system/services/"
    "http:kube-prometheus-stack-alertmanager:9093/proxy/api/v2/alerts"
)


class Preview(TypedDict):
    """Counts and candidate node cards."""

    active: int
    candidate_cards: list[dict[str, str | int]]
    independent_pod_signals: int


def preview(alerts: list[dict[str, dict[str, str]]], pods: dict[tuple[str, str], str]) -> Preview:
    """Count candidates, not proven causes. Never use this snapshot to silence alerts."""
    active = [a["labels"] for a in alerts if a["status"]["state"] == "active"]
    roots = Counter(
        (a["prometheus"], a["node"])
        for a in active
        if a.get("alertname") == "KubeNodeNotReady"
        and a.get("severity") == "warning"
        and a.get("node")
        and a.get("prometheus")
    )
    linked: Counter[tuple[str, str]] = Counter()
    for a in active:
        if a.get("alertname") != "KubePodNotReady" or a.get("severity") != "warning":
            continue
        node = pods.get((a.get("namespace", ""), a.get("pod", "")), "")
        key = (a.get("prometheus", ""), node)
        if node and roots[key] == 1:
            linked[key] += 1
    return {
        "active": len(active),
        "candidate_cards": [
            {"prometheus": source, "node": node, "pod_warnings": count}
            for (source, node), count in sorted(linked.items())
        ],
        "independent_pod_signals": sum(a.get("alertname") == "KubePodNotReady" for a in active)
        - sum(linked.values()),
    }


def read(*args: str) -> str:
    """Read only the Socrat context, regardless of the current kubectl default."""
    return subprocess.check_output(
        ["kubectl", "--context", "Socrat", "--request-timeout=15s", "get", *args],
        text=True,
    )


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from services.spi.backend.incident_shadow import summarize

    alerts = json.loads(read("--raw", ALERTS))
    rows = read(
        "pods",
        "-A",
        "--no-headers",
        "-o",
        "custom-columns=NS:.metadata.namespace,P:.metadata.name,N:.spec.nodeName",
    )
    pods = {
        (ns, pod): node
        for ns, pod, node in (line.split() for line in rows.splitlines())
        if node != "<none>"
    }
    print(json.dumps({**preview(alerts, pods), **summarize(alerts)}, indent=2))
