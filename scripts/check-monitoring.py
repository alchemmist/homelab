"""Check Prometheus scrape targets and alert rules via kubectl on a remote host."""

import argparse
import json
import shlex
import subprocess
import time
import urllib.parse
from http import HTTPStatus
from pathlib import Path
from typing import cast

NAMESPACE = "cattle-monitoring-system"
PROMETHEUS_SERVICE = "kube-prometheus-stack-prometheus:9090"

# A decoded Kubernetes/Prometheus/Grafana JSON node.
type _JSON = dict[str, object]


def _get(node: object, key: str) -> _JSON:
    """Return a nested JSON mapping field, narrowed from an opaque node."""
    return cast("_JSON", cast("_JSON", node)[key])


def _get_list(node: object, key: str) -> list[object]:
    """Return a nested JSON list field, narrowed from an opaque node."""
    return cast("list[object]", cast("_JSON", node)[key])


def kubectl(host: str, *args: str) -> object:
    """Run kubectl on the remote host over ssh and parse its JSON stdout."""
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, shlex.join(["kubectl", *args])],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode:
        raise RuntimeError("kubectl failed: " + result.stderr[-1000:])
    return json.loads(result.stdout)


def prometheus(host: str, endpoint: str, params: dict[str, str] | None = None) -> _JSON:
    """Proxy a Prometheus HTTP API call through kubectl and return its data payload."""
    proxy = f"/api/v1/namespaces/{NAMESPACE}/services/http:{PROMETHEUS_SERVICE}/proxy/api/v1"
    path = f"{proxy}/{endpoint}"
    if params:
        path += "?" + urllib.parse.urlencode(params)
    result = cast("_JSON", kubectl(host, "get", "--raw", path))
    if result.get("status") != "success":
        msg = "Prometheus API returned an unsuccessful result"
        raise RuntimeError(msg)
    return cast("_JSON", result["data"])


def query(host: str, expression: str, timestamp: int | None = None) -> list[object]:
    """Run an instant Prometheus query and return its raw result vector."""
    params = {"query": expression}
    if timestamp is not None:
        params["time"] = str(timestamp)
    return cast("list[object]", prometheus(host, "query", params)["result"])


def require(condition: object, description: str) -> None:
    """Print a PASS line when the condition holds, otherwise abort with the description."""
    if not condition:
        raise RuntimeError(description)
    print("PASS:", description)


def target_summary(targets: list[_JSON]) -> dict[str, dict[str, int]]:
    """Count up/down scrape targets per job label."""
    summary: dict[str, dict[str, int]] = {}
    for target in targets:
        job = cast(
            "str", cast("_JSON", target.get("labels", {})).get("job", "<unknown>")
        )
        counts = summary.setdefault(job, {"up": 0, "down": 0})
        counts["up" if target.get("health") == "up" else "down"] += 1
    return summary


def remote_http_status(
    host: str,
    url: str,
    resolve_address: str | None = None,
    forwarded_for: str | None = None,
    interface: str | None = None,
    *,
    public_absence: bool = False,
) -> int:
    """Probe a URL over ssh+curl on the host and return its final HTTP status code."""
    command = [
        "curl",
        "--silent",
        "--show-error",
        "--noproxy",
        "*",
        "--connect-timeout",
        "10",
        "--max-time",
        "30",
        "--write-out",
        "\n%{http_code}",
    ]
    if public_absence:
        command += ["--insecure"]
    else:
        command += ["--output", "/dev/null"]
    if resolve_address:
        parsed = urllib.parse.urlsplit(url)
        command += [
            "--resolve",
            f"{parsed.hostname}:{parsed.port or 443}:{resolve_address}",
        ]
    if interface:
        command += ["--interface", interface]
    if forwarded_for:
        command += ["--header", f"X-Forwarded-For: {forwarded_for}"]
    command.append(url)
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, shlex.join(command)],
        check=False,
        capture_output=True,
        text=True,
        timeout=45,
    )
    if result.returncode:
        raise RuntimeError("HTTP probe failed: " + result.stderr[-1000:])
    body, _, status = result.stdout.rpartition("\n")
    if public_absence:
        require(
            body.strip() == "404 page not found",
            "public HTTPS returns only the ingress default 404 body",
        )
    return int(status)


def _check_nodes(host: str) -> tuple[set[str], dict[str, str], int, int]:
    """Verify every cluster node is Ready and return per-node identities."""
    nodes = cast(
        "list[_JSON]",
        cast("_JSON", kubectl(host, "get", "nodes", "-o", "json"))["items"],
    )
    names = {cast("str", cast("_JSON", node["metadata"])["name"]) for node in nodes}
    node_addresses: dict[str, str] = {}
    for node in nodes:
        name = cast("str", cast("_JSON", node["metadata"])["name"])
        address = next(
            (
                cast("str", a["address"])
                for a in cast(
                    "list[_JSON]", cast("_JSON", node["status"]).get("addresses", [])
                )
                if a["type"] == "InternalIP"
            ),
            None,
        )
        require(address is not None, f"node {name} has an InternalIP")
        node_addresses[name] = cast("str", address)
    etcd_count = sum(
        "node-role.kubernetes.io/etcd"
        in cast("_JSON", cast("_JSON", node["metadata"]).get("labels", {}))
        for node in nodes
    )
    require(
        all(
            any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in cast(
                    "list[_JSON]", cast("_JSON", node["status"])["conditions"]
                )
            )
            for node in nodes
        ),
        f"all {len(nodes)} nodes Ready",
    )
    return names, node_addresses, len(nodes), etcd_count


def _wait_for_targets(host: str, wait_seconds: int) -> list[_JSON]:
    """Wait until every Prometheus scrape target reports up."""
    deadline = time.monotonic() + max(0, wait_seconds)
    targets: list[_JSON] = []
    while True:
        targets = cast("list[_JSON]", prometheus(host, "targets")["activeTargets"])
        if targets and all(target.get("health") == "up" for target in targets):
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(min(5, max(0, deadline - time.monotonic())))
    return targets


def _check_targets(host: str, wait_seconds: int) -> None:
    """Report scrape target health and require every target to be up."""
    targets = _wait_for_targets(host, wait_seconds)
    require(bool(targets), "Prometheus discovered scrape targets")
    print("Target counts:", json.dumps(target_summary(targets), sort_keys=True))
    failures = [
        {key: target.get(key) for key in ("scrapePool", "scrapeUrl", "lastError")}
        for target in targets
        if target.get("health") != "up"
    ]
    require(
        not failures,
        "all active targets UP" + (": " + json.dumps(failures) if failures else ""),
    )


def _check_queries(
    host: str, names: set[str], node_count: int, etcd_count: int
) -> None:
    """Verify exporter, kubelet, etcd and kube-state-metrics coverage queries."""
    checks = [
        ("count(node_uname_info)", node_count, "node exporter coverage"),
        ('count(kubelet_node_name{job="kubelet"})', node_count, "kubelet coverage"),
        (
            'count(etcd_server_has_leader{job="kube-etcd"} == 1)',
            etcd_count,
            "etcd members have leader",
        ),
    ]
    for expression, expected, label in checks:
        values = query(host, expression)
        require(
            len(values) == 1
            and float(
                cast("str", cast("list[object]", cast("_JSON", values[0])["value"])[1])
            )
            == expected,
            f"{label}: expected {expected}",
        )
    reported = {
        _get(item, "metric").get("node") for item in query(host, "kube_node_info")
    }
    require(reported == names, "kube-state-metrics covers current node names")
    for metric in [
        "node_memory_MemAvailable_bytes",
        "node_filesystem_avail_bytes",
        "container_cpu_usage_seconds_total",
        "kube_pod_container_status_restarts_total",
        "apiserver_request_total",
        "scheduler_pending_pods",
        "workqueue_depth",
    ]:
        require(bool(query(host, metric)), metric + " present")


def _check_storage(host: str) -> dict[str, str]:
    """Verify the monitoring PVCs and their local-path node pinning."""
    pvcs = cast(
        "list[_JSON]",
        _get(kubectl(host, "-n", NAMESPACE, "get", "pvc", "-o", "json"), "items"),
    )
    pvc_uids = {
        cast("str", _get(pvc, "metadata")["name"]): cast(
            "str", _get(pvc, "metadata")["uid"]
        )
        for pvc in pvcs
    }
    minimum_pvc_count = 3
    require(
        len(pvcs) >= minimum_pvc_count,
        "Prometheus, Grafana and Alertmanager persistent claims exist",
    )
    volumes = {
        cast("str", _get(volume, "metadata")["name"]): volume
        for volume in cast(
            "list[_JSON]", _get(kubectl(host, "get", "pv", "-o", "json"), "items")
        )
    }
    for pvc in pvcs:
        name = cast("str", _get(pvc, "metadata")["name"])
        require(
            _get(pvc, "status")["phase"] == "Bound"
            and _get(pvc, "spec")["storageClassName"] == "local-path",
            name + " bound to local-path",
        )
        volume = volumes[cast("str", _get(pvc, "spec")["volumeName"])]
        affinity = cast("_JSON", _get(volume, "spec").get("nodeAffinity", {}))
        required = cast("_JSON", affinity.get("required", {}))
        terms = cast("list[object]", required.get("nodeSelectorTerms", []))
        expected = "socrat-0" if name.startswith("prometheus-") else "socrat-1"
        require(
            bool(terms)
            and all(
                any(
                    e["key"] == "kubernetes.io/hostname"
                    and e["operator"] == "In"
                    and e["values"] == [expected]
                    for e in cast(
                        "list[_JSON]", cast("_JSON", term).get("matchExpressions", [])
                    )
                )
                for term in terms
            ),
            name + " pinned to " + expected,
        )
    return pvc_uids


def _check_pods(host: str) -> None:
    """Require Ready monitoring pods with explicit memory requests and limits."""
    pods = cast(
        "list[_JSON]",
        _get(kubectl(host, "-n", NAMESPACE, "get", "pods", "-o", "json"), "items"),
    )
    for pod in pods:
        status = _get(pod, "status")
        if status.get("phase") in ["Succeeded", "Failed"]:
            continue
        require(
            any(
                condition["type"] == "Ready" and condition["status"] == "True"
                for condition in cast("list[_JSON]", status.get("conditions", []))
            ),
            cast("str", _get(pod, "metadata")["name"]) + " Ready",
        )
        for container in cast(
            "list[_JSON]", _get_list(_get(pod, "spec"), "containers")
        ):
            resources = cast("_JSON", container.get("resources", {}))
            require(
                bool(cast("_JSON", resources.get("requests", {})).get("memory"))
                and bool(cast("_JSON", resources.get("limits", {})).get("memory")),
                cast("str", _get(pod, "metadata")["name"])
                + "/"
                + cast("str", container["name"])
                + " has memory request and limit",
            )


def _check_overview_dashboard(host: str) -> None:
    """Verify the provisioned Overview dashboard and its health panel."""
    dashboard = kubectl(
        host,
        "get",
        "--raw",
        f"/api/v1/namespaces/{NAMESPACE}/services/http:kube-prometheus-stack-grafana:80/proxy/api/dashboards/uid/socrat-overview",
    )
    require(
        cast("_JSON", cast("_JSON", dashboard).get("dashboard", {})).get("title")
        == "Overview",
        "Overview dashboard provisioned in Grafana",
    )
    health_panel_id = 5
    panels = cast("list[_JSON]", _get(_get(dashboard, "dashboard"), "panels"))
    health = next(panel for panel in panels if panel["id"] == health_panel_id)
    first_target = cast("_JSON", _get_list(health, "targets")[0])
    expr = cast("str", first_target["expr"])
    require(
        health["type"] == "stat"
        and "ALERTS{" in expr
        and "KubePodNotReady" in expr
        and _get(health, "options")["colorMode"] == "background_solid",
        "Cluster health shows alert counts in colored cards",
    )


def _check_alert_rules(host: str) -> None:
    """Verify alerting rules, Rancher links and description accuracy."""
    rules = kubectl(
        host,
        "get",
        "--raw",
        f"/api/v1/namespaces/{NAMESPACE}/services/http:kube-prometheus-stack-grafana:80/proxy/api/prometheus/prometheus/api/v1/rules",
    )
    require(
        cast("_JSON", rules).get("status") == "success",
        "Grafana can read Prometheus alert rules",
    )
    alert_rules: dict[str, _JSON] = {
        cast("str", rule["name"]): rule
        for group in cast("list[_JSON]", _get(_get(rules, "data"), "groups"))
        for rule in cast("list[_JSON]", _get(group, "rules"))
        if rule.get("type") == "alerting"
    }
    for name, resource in [
        ("KubePodNotReady", "pod"),
        ("KubePodCrashLooping", "pod"),
        ("KubeNodeNotReady", "node"),
        ("KubeNodeUnreachable", "node"),
    ]:
        url = cast("_JSON", alert_rules[name].get("annotations", {})).get(
            "rancher_url", ""
        )
        suffix = (
            "{{ $labels.namespace }}/{{ $labels.pod }}"
            if resource == "pod"
            else "{{ $labels.node }}"
        )
        require(
            url
            == f"https://rancher.socrat.alchemmist.xyz/dashboard/c/local/explorer/{resource}/"
            + suffix,
            f"{name} links to its Rancher resource",
        )
    for name in ["KubePodNotReady", "KubeNodeNotReady"]:
        require(
            "becomes Firing after"
            in cast("str", _get(_get(alert_rules[name], "annotations"), "description")),
            f"{name} description is accurate during Pending",
        )
    for name in ["KubeMemoryOvercommit", "KubeCPUOvercommit"]:
        require(
            _get(alert_rules[name], "annotations").get("rancher_url")
            == "https://rancher.socrat.alchemmist.xyz/dashboard/c/local/explorer",
            f"{name} links to the Rancher cluster",
        )


def _check_catalog(host: str) -> None:
    """Verify only the curated primary and embedded Rancher dashboards exist."""
    catalog = kubectl(
        host,
        "get",
        "--raw",
        f"/api/v1/namespaces/{NAMESPACE}/services/http:kube-prometheus-stack-grafana:80/proxy/api/search?limit=1000",
    )
    dashboards = [
        item for item in cast("list[_JSON]", catalog) if item.get("type") == "dash-db"
    ]
    primary = {
        cast("str", item["uid"]): cast("str", item["title"])
        for item in dashboards
        if not item.get("folderUid")
    }
    require(
        primary
        == {
            "socrat-overview": "Overview",
            "socrat-nodes": "Nodes",
            "socrat-services": "Services",
            "socrat-llm": "LLM",
            "socrat-llm-keys": "LLM key activity",
            "socrat-metrics": "Metrics",
            "socrat-traffic-light": "Traffic-light panel",
        },
        "Only the seven primary dashboards appear at the root",
    )
    expected_embedded_count = 12
    embedded = [item for item in dashboards if item.get("folderTitle") == "Rancher"]
    require(
        len(embedded) == expected_embedded_count
        and all(
            not cast("str", item["title"]).startswith(("[Rancher] ", "Rancher / "))
            for item in embedded
        ),
        "Embedded Rancher dashboards are grouped without title prefixes",
    )
    require(
        len(dashboards) == len(primary) + expected_embedded_count
        and all(
            not item.get("folderUid") or item.get("folderTitle") == "Rancher"
            for item in dashboards
        ),
        "Only primary and embedded Rancher dashboards are installed",
    )


def _check_rancher_node_dashboards(host: str, node_addresses: dict[str, str]) -> None:
    """Verify the embedded Rancher node dashboards resolve and query every node."""
    for uid in ["rancher-node-1", "rancher-node-detail-1"]:
        node_dashboard = _get(
            kubectl(
                host,
                "get",
                "--raw",
                f"/api/v1/namespaces/{NAMESPACE}/services/http:kube-prometheus-stack-grafana:80/proxy/api/dashboards/uid/{uid}",
            ),
            "dashboard",
        )
        templating = _get(node_dashboard, "templating")
        resolver = next(
            v
            for v in cast("list[_JSON]", _get_list(templating, "list"))
            if v["name"] == "exporter_instance"
        )
        expression = cast("str", resolver["definition"]).removeprefix("query_result(")[
            :-1
        ]
        panels = cast("list[_JSON]", _get_list(node_dashboard, "panels"))
        cpu = cast(
            "str",
            next(
                cast("_JSON", t)["expr"]
                for p in panels
                if p.get("title") == "CPU Utilization"
                for t in _get_list(p, "targets")
            ),
        )
        for name, address in node_addresses.items():
            resolved = query(host, expression.replace("$instance", address + ":9796"))
            require(len(resolved) == 1, f"{uid} resolves Rancher instance for {name}")
            first = cast("_JSON", resolved[0])
            require(
                _get(first, "metric").get("nodename") == name,
                f"{uid} resolves Rancher instance for {name}",
            )
            actual = cast("str", _get(first, "metric")["instance"])
            require(
                bool(
                    query(
                        host,
                        cpu.replace("$exporter_instance", actual).replace(
                            "$__rate_interval", "2m"
                        ),
                    )
                ),
                f"{uid} CPU query returns data for {name}",
            )


def _check_public_absence(args: argparse.Namespace) -> None:
    """Confirm Grafana stays unreachable from the public address with any source."""
    url = args.grafana_url.rstrip("/") + "/api/search"
    require(
        remote_http_status(
            args.ssh_host,
            url,
            args.grafana_private_address,
            interface=args.grafana_private_source,
        )
        == HTTPStatus.OK,
        "WireGuard Grafana API works without credentials",
    )
    hostname = urllib.parse.urlsplit(args.grafana_url).hostname
    ingresses = cast(
        "list[_JSON]",
        _get(kubectl(args.ssh_host, "get", "ingress", "-A", "-o", "json"), "items"),
    )
    for ingress in ingresses:
        spec = cast("_JSON", ingress.get("spec", {}))
        for rule in cast("list[_JSON]", spec.get("rules", [])):
            if rule.get("host") != hostname:
                continue
            paths = cast(
                "list[object]", cast("_JSON", rule.get("http", {})).get("paths", [])
            )
            labels = cast("_JSON", _get(ingress, "metadata").get("labels", {}))
            solver = labels.get("acme.cert-manager.io/http01-solver") == "true"
            require(
                solver
                and bool(paths)
                and all(
                    cast("str", cast("_JSON", path).get("path", "")).startswith(
                        "/.well-known/acme-challenge/"
                    )
                    for path in paths
                ),
                "no permanent public Grafana Ingress: "
                + cast("str", _get(ingress, "metadata")["name"]),
            )
    print("PASS: no permanent public Grafana Ingress exists")
    require(
        remote_http_status(
            args.ssh_host, url, args.grafana_public_address, public_absence=True
        )
        == HTTPStatus.NOT_FOUND,
        "home LAN public address has no Grafana route",
    )
    for forwarded_for in [None, "10.250.0.4", "192.168.0.24"]:
        require(
            remote_http_status(
                args.external_ssh_host,
                url,
                args.grafana_public_address,
                forwarded_for=forwarded_for,
                public_absence=True,
            )
            == HTTPStatus.NOT_FOUND,
            "external public address has no Grafana route"
            + (
                f" with spoofed X-Forwarded-For: {forwarded_for}"
                if forwarded_for
                else ""
            ),
        )


def _check_anonymous_viewer(host: str) -> None:
    """Verify the internal anonymous Grafana Viewer can find the Overview."""
    search = kubectl(
        host,
        "get",
        "--raw",
        f"/api/v1/namespaces/{NAMESPACE}/services/http:kube-prometheus-stack-grafana:80/proxy/api/search",
    )
    require(
        isinstance(search, list)
        and any(item.get("uid") == "socrat-overview" for item in search),
        "internal anonymous Grafana Viewer can find Overview",
    )


def _persist_snapshots(
    host: str, args: argparse.Namespace, pvc_uids: dict[str, str]
) -> None:
    """Write or compare the persistence baseline snapshots as requested."""
    timestamp = int(time.time()) - 60
    snapshot = {
        "timestamp": timestamp,
        "samples": query(host, "node_uname_info", timestamp),
        "pvc_uids": pvc_uids,
    }
    if args.snapshot:
        require(
            bool(snapshot["samples"]),
            "historical samples available for persistence baseline",
        )
        args.snapshot.write_text(json.dumps(snapshot, indent=2) + "\n")
        print("Persistence baseline saved:", args.snapshot)
    if args.compare:
        baseline = json.loads(args.compare.read_text())
        require(
            snapshot["pvc_uids"] == baseline["pvc_uids"],
            "PVC identities unchanged after controlled restart",
        )
        saved = sorted(
            baseline["samples"],
            key=lambda item: json.dumps(item["metric"], sort_keys=True),
        )
        current = sorted(
            query(host, "node_uname_info", baseline["timestamp"]),
            key=lambda item: json.dumps(cast("_JSON", item)["metric"], sort_keys=True),
        )
        require(
            bool(saved) and current == saved,
            "historical Prometheus samples survived controlled restart",
        )


def main() -> None:
    """Run every monitoring readiness check over ssh+kubectl on the target host."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-host", default="socrat-0")
    parser.add_argument(
        "--grafana-url", default="https://grafana.socrat.alchemmist.xyz"
    )
    parser.add_argument("--external-ssh-host", default="socrat-2-direct")
    parser.add_argument("--grafana-private-address", default="10.250.0.3")
    parser.add_argument("--grafana-private-source", default="10.250.0.1")
    parser.add_argument("--grafana-public-address", default="109.173.40.247")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--wait-seconds", type=int, default=120)
    args = parser.parse_args()
    names, node_addresses, node_count, etcd_count = _check_nodes(args.ssh_host)
    _check_targets(args.ssh_host, args.wait_seconds)
    _check_queries(args.ssh_host, names, node_count, etcd_count)
    pvc_uids = _check_storage(args.ssh_host)
    _check_pods(args.ssh_host)
    _check_overview_dashboard(args.ssh_host)
    _check_alert_rules(args.ssh_host)
    _check_catalog(args.ssh_host)
    _check_rancher_node_dashboards(args.ssh_host, node_addresses)
    _check_public_absence(args)
    _check_anonymous_viewer(args.ssh_host)
    _persist_snapshots(args.ssh_host, args, pvc_uids)


if __name__ == "__main__":
    main()
