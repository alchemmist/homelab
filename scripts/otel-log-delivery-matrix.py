"""Bounded native Loki per-source delivery counters; never fetch log bodies.

Observed counts are delivery evidence, not SDK coverage or explanations for
missing sources. Join against the independently captured source registry.

Needs cluster Service DNS. On qualified hosts use the unit-private resolver;
see docs/observability/logging/logging-coverage-acceptance.md.
"""

import argparse
import json
import math
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import cast, override

QUERIES = {
    "podContainers": (
        "sum by (k8s_namespace_name,audit_pod,audit_container) "
        '(count_over_time({k8s_namespace_name!=""} '
        '| label_format audit_pod="{{.k8s_pod_name}}", '
        'audit_container="{{.k8s_container_name}}" [1h]))'
    ),
    "hostUnits": 'sum by (host_name,service_name) (count_over_time({host_name!=""} [1h]))',
}
MAX_SERIES = 3000


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the native client certificate scoped to the selected Service."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Reject redirects, including POST-to-GET rewrites."""


def select_counts(document: object) -> list[object]:
    """Validate a native delivery-count vector and return its points.

    Only finite non-negative counters with reviewed metadata labels are
    accepted; a failed, partial or wrongly typed query never yields data.
    """
    data = cast("dict[str, object]", document)
    payload = cast("dict[str, object]", data["data"])
    if (
        data.get("status") != "success"
        or data.get("warnings")
        or payload.get("resultType") != "vector"
    ):
        msg = "Native count query failed/partial/wrong type"
        raise ValueError(msg)
    results = cast("list[object]", payload["result"])
    if len(results) > MAX_SERIES:
        msg = "Metadata-only delivery matrix exceeds source budget"
        raise ValueError(msg)
    for point in results:
        row = cast("dict[str, object]", point)
        count = float(cast("str", cast("list[object]", row["value"])[1]))
        if not math.isfinite(count) or count < 0:
            msg = "Invalid log count"
            raise ValueError(msg)
        labels = cast("dict[str, str]", row.get("metric", {}))
        for key, value in labels.items():
            if key not in {
                "k8s_namespace_name",
                "audit_pod",
                "audit_container",
                "host_name",
                "service_name",
            } or not re.fullmatch(r"[A-Za-z0-9_.@:-]{0,253}", value):
                msg = "Unexpected metadata label or value"
                raise ValueError(msg)
    return results


def partitions(name: str) -> list[str]:
    """Keep the host rollup below the server series limit without losing new hosts."""
    query = QUERIES[name]
    if name != "hostUnits":
        return [query]
    hosts = [f"socrat-{i}" for i in range(6)]
    selectors = [f'host_name="{host}"' for host in hosts]
    selectors.append('host_name!="",host_name!~"' + "|".join(hosts) + '"')
    return [query.replace('host_name!=""', selector) for selector in selectors]


def run(output: Path) -> None:
    """Collect the bounded per-source delivery counters into a fresh file.

    Never fetches or saves log bodies; the result is delivery evidence only
    and must be joined against the independently captured source registry.
    """
    os.umask(0o077)
    if os.geteuid() != 0:
        msg = "Root-only native client credential access required"
        raise ValueError(msg)
    root = Path("/var/lib/homelab-otel/tls")
    context = ssl.create_default_context(cafile=str(root / "ca.crt"))
    context.load_cert_chain(str(root / "client.crt"), str(root / "client.key"))
    result: dict[str, object] = {
        "observedAtUnix": time.time(),
        "windowSeconds": 3600,
        "logBodiesFetchedOrSaved": False,
        "fullSourceCoverageAccepted": False,
        "missingSourceClassificationStillRequired": True,
    }
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )
    endpoint = (
        "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100/loki/api/v1/query?"
    )
    for name in QUERIES:
        remaining = 4 * 1024**2
        rows: list[object] = []
        for query in partitions(name):
            url = endpoint + urllib.parse.urlencode(
                {"query": query, "time": result["observedAtUnix"]}
            )
            with opener.open(url, timeout=4) as response:
                data = response.read(remaining + 1)
            remaining -= len(data)
            if remaining < 0:
                msg = "Metadata response exceeded budget"
                raise ValueError(msg)
            rows.extend(select_counts(json.loads(data)))
            if len(rows) > MAX_SERIES:
                msg = "Combined delivery matrix exceeds source budget"
                raise ValueError(msg)
        result[name] = rows
    with output.open("x") as target:
        target.write(json.dumps(result, indent=2) + "\n")
    sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)
