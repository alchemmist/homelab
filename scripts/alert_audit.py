"""Read-only Socrat rule inventory and bounded aggregate history. Never print envelopes."""

import argparse
import csv
import hashlib
import json
import re
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Iterator
from typing import TypedDict, cast
from urllib.parse import urlencode

BASE = "/api/v1/namespaces/cattle-monitoring-system/services/http:"
LOCAL = "kube-prometheus-stack-prometheus"


class Rule(TypedDict):
    """Monitoring rule fields used for inventory."""

    name: str
    query: str
    labels: dict[str, str]
    duration: float
    health: str


class Group(TypedDict):
    """Monitoring group with its source file."""

    name: str
    file: str
    interval: float
    rules: list[Rule]


class Series(TypedDict):
    """Range query samples."""

    metric: dict[str, str]
    values: list[tuple[float, str]]


class Data(TypedDict, total=False):
    """Fields selected from rule and range responses."""

    groups: list[Group]
    result: list[Series]


def get(service: str, path: str, **params: str | int) -> Data:
    """Require a complete monitoring response."""
    url = BASE + service + ":9090/proxy/api/v1/" + path + "?" + urlencode(params)
    raw = subprocess.check_output(
        [
            "kubectl",
            "--context",
            "Socrat",
            "--request-timeout=30s",
            "get",
            "--raw",
            url,
        ],
        stderr=subprocess.DEVNULL,
        timeout=35,
    )
    response = json.loads(raw)
    if response.get("status") != "success" or response.get("warnings"):
        msg = "Incomplete monitoring response"
        raise ValueError(msg)
    return cast("Data", response["data"])


def owners() -> dict[str, str]:
    """Index rule resources by tracking owner."""
    url = "/apis/monitoring.coreos.com/v1/namespaces/cattle-monitoring-system/prometheusrules"
    data = json.loads(
        subprocess.check_output(
            [
                "kubectl",
                "--context",
                "Socrat",
                "--request-timeout=20s",
                "get",
                "--raw",
                url,
            ],
            timeout=25,
        )
    )
    result = {}
    for item in data["items"]:
        meta = item["metadata"]
        tracking = meta.get("annotations", {}).get("argocd.argoproj.io/tracking-id", "unowned")
        result[meta["namespace"] + "-" + meta["name"]] = tracking.split(":")[0]
    return result


def inventory(groups: list[Group], ownership: dict[str, str]) -> Iterator[tuple[object, ...]]:
    """Yield redacted rule metadata and expression digests."""
    for group in groups:
        source = re.sub(r"-[0-9a-f-]{36}\.yaml$", "", group["file"].split("/")[-1])
        for rule in group["rules"]:
            digest = hashlib.sha256(
                json.dumps([rule["query"], rule["labels"]], sort_keys=True).encode()
            ).hexdigest()
            yield (
                ownership.get(source, "unowned"),
                source,
                group["name"],
                rule["name"],
                rule["labels"].get("severity", "unknown"),
                rule["duration"],
                group["interval"],
                rule["health"],
                digest,
            )


def history(service: str, days: int, end: int) -> Iterator[dict[str, object]]:
    """Aggregate bounded daily samples by alert name."""
    queries = {
        "firing": 'count by(alertname) (ALERTS{alertstate="firing"})',
        "watchdog": 'count(ALERTS{alertname="Watchdog",alertstate="firing"})',
        "webhook_attempts": (
            'sum(increase(alertmanager_notifications_total{integration="webhook"}[1h]))'
        ),
        "webhook_failures": (
            'sum(increase(alertmanager_notifications_failed_total{integration="webhook"}[1h]))'
        ),
    }
    for day in range(days):
        stop = end - 86400 * day
        record: dict[str, object] = {"end_utc_epoch": stop, "service": service}
        for name, query in queries.items():
            step = 300 if name in ("firing", "watchdog") else 3600
            options = (
                {
                    "dedup": "true",
                    "partial_response": "false",
                    "max_source_resolution": "0s",
                }
                if service == "thanos-query"
                else {}
            )
            try:
                rows = get(
                    service,
                    "query_range",
                    query=query,
                    start=stop - 86400 + step,
                    end=stop,
                    step=step,
                    **options,
                )["result"]
                values: defaultdict[str, float] = defaultdict(float)
                totals: defaultdict[float, float] = defaultdict(float)
                for row in rows:
                    for timestamp, value in row["values"]:
                        totals[timestamp] += float(value)
                        values[row["metric"].get("alertname", name)] += float(value)
                if not totals:
                    record[name] = None
                elif name == "firing":
                    record[name] = {
                        "peak": max(totals.values()),
                        "series_samples": dict(
                            sorted(values.items(), key=lambda item: item[1], reverse=True)
                        ),
                    }
                else:
                    record[name] = {
                        "samples": len(totals),
                        "expected": 86400 // step,
                        "sum": sum(totals.values()),
                    }
            except (subprocess.SubprocessError, ValueError, KeyError):
                record[name] = "unknown"
        yield record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=range(1, 31))
    parser.add_argument("--thanos", action="store_true")
    args = parser.parse_args()
    if args.days:
        for row in history(
            "thanos-query" if args.thanos else LOCAL,
            args.days,
            int(time.time()) // 3600 * 3600,
        ):
            print(json.dumps(row), flush=True)
    else:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(
            [
                "argo_application",
                "source",
                "group",
                "alert",
                "severity",
                "for_seconds",
                "interval_seconds",
                "health",
                "expression_labels_sha256",
            ]
        )
        writer.writerows(sorted(inventory(get(LOCAL, "rules", type="alert")["groups"], owners())))
