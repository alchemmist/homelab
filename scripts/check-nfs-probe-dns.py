"""Read scheduled NFS, gateway or full catalog results without contacting targets."""

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from ipaddress import IPv4Address
from pathlib import Path
from typing import TypedDict, cast
from urllib.parse import urlencode, urlsplit

EDGES = {"edge-home", "edge-moscow", "edge-vps"}
MAX_SAMPLE_AGE_SECONDS = 30
EXPECTED_EXPORTERS = 2
NS = "cattle-monitoring-system"
TARGET = "nfs-server.storage.svc.cluster.local:2049"
LEGACY_TARGET = "192.168.0.23:2049"
SELECTOR = 'probe_success{job="service-probes",service_id="nfs"}'


GATEWAY = "http://private-gateway-health-socrat-0.syncthing.svc.cluster.local:18444/healthz"
GATEWAY_IP = "http://10.250.0.1:18444/healthz"
GATEWAY_SELECTOR = 'probe_success{job="service-probes",service_id="syncthing-0"}'


class ProbeConfig(TypedDict, total=False):
    """Consumed fields of a live endpoint or frozen scrape job."""

    job_name: str
    metrics_path: str
    path: str
    params: dict[str, list[str]]
    relabel_configs: list[dict[str, str]]
    relabelings: list[dict[str, str]]


class SliceMetadata(TypedDict):
    """Identity and ownership fields of a scheduled probe slice."""

    name: str
    labels: dict[str, str]
    ownerReferences: list[dict[str, str]]
    deletionTimestamp: str | None


class Endpoint(TypedDict):
    """One slice target and its readiness state."""

    addresses: list[str]
    nodeName: str
    conditions: dict[str, bool]


class EndpointSlice(TypedDict):
    """Slice fields used for exact scheduled address verification."""

    metadata: SliceMetadata
    ports: list[dict[str, object]]
    endpoints: list[Endpoint]
    addressType: str


class ServiceSpec(TypedDict):
    """Service fields relevant to selector and port ownership."""

    clusterIP: str
    selector: dict[str, str]
    ports: list[dict[str, object]]


class Sample(TypedDict):
    """One instant-vector result with its original label set."""

    metric: dict[str, str]
    value: tuple[float, str]


class Pod(TypedDict):
    """Pod fields relevant to deletion and readiness."""

    metadata: dict[str, str]
    status: dict[str, list[dict[str, str]]]


def kube(*args: str, namespace: str = NS) -> dict[str, object]:
    """Return bounded read-only kubectl output as JSON."""
    command = [
        "kubectl",
        "--context",
        "Socrat",
        "--request-timeout=8s",
        "-n",
        namespace,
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


def fresh_samples(selector: str) -> list[Sample]:
    """Ignore historical series at one evaluation instant."""
    now = time.time()
    stamps = {key(r): float(r["value"][1]) for r in query(f"timestamp({selector})", now)}
    return [
        r
        for r in query(selector, now)
        if 0 <= now - stamps.get(key(r), 0) <= MAX_SAMPLE_AGE_SECONDS
    ]


def catalog_rows(items: list[ProbeConfig], *, frozen: bool) -> Counter[tuple[str, str, str]]:
    """Keep duplicates visible and tolerate only the exporter self-scrape outside /probe."""
    rows: Counter[tuple[str, str, str]] = Counter()
    prefix = f"serviceMonitor/{NS}/monitoring-service-probes/"
    for item in items:
        if frozen and not item["job_name"].startswith(prefix):
            continue
        path = item.get("metrics_path", "/metrics") if frozen else item.get("path", "/metrics")
        rules = item.get("relabel_configs", []) if frozen else item.get("relabelings", [])
        ids = [
            r["replacement"]
            for r in rules
            if r.get("target_label" if frozen else "targetLabel") == "service_id"
        ]
        if path == "/metrics" and not ids and not item.get("params"):
            continue
        if path != "/probe" or set(item["params"]) != {"module", "target"}:
            msg = "unexpected probe contract"
            raise ValueError(msg)
        (service,) = ids
        (target,) = item["params"]["target"]
        (module,) = item["params"]["module"]
        rows[service, target, module] += 1
    return rows


def expected_catalog(targets: list[dict[str, str]]) -> Counter[tuple[str, str, str]]:
    """Allow numeric targets only for the three per-entrance TCP checks."""
    expected: Counter[tuple[str, str, str]] = Counter()
    ids = set()
    entrances = set()
    for t in targets:
        service, url, module = t["id"], t["url"], t["module"]
        if service in ids:
            msg = "duplicate service id"
            raise ValueError(msg)
        ids.add(service)
        if service in EDGES:
            ip, port = url.split(":")
            address = IPv4Address(ip)
            if (
                address in entrances
                or not address.is_global
                or address.is_multicast
                or port != "443"
                or module != "tcp_connect"
            ):
                msg = "unexpected edge check"
                raise ValueError(msg)
            entrances.add(address)
        elif service == "lms":
            if url != "https://lms.alchemmist.xyz/" or module != "http_3xx":
                msg = "unexpected redirect check"
                raise ValueError(msg)
        else:
            parsed = urlsplit("//" + url if module == "tcp_connect" else url)
            if parsed.username is not None or not (parsed.hostname or "").endswith(
                ".svc.cluster.local"
            ):
                msg = "unexpected internal probe address"
                raise ValueError(msg)
        expected[service, url, module] += 1
    if not (EDGES | {"lms", "syncthing-0", "nfs"}).issubset(ids):
        msg = "incomplete catalog"
        raise ValueError(msg)
    return expected


def catalog(ready: set[str]) -> int:
    """Compare Git, both live configuration sources and the fresh exporter pair per ID."""
    import yaml

    path = Path(__file__).resolve().parents[1] / "charts/monitoring-k3s/values.yaml"
    monitor = kube("get", "servicemonitor", "monitoring-service-probes", "-o", "json")
    cm = kube("get", "cm", "otel-cluster-config", "-o", "json")
    try:
        targets = yaml.safe_load(path.read_text())["serviceProbes"]["targets"]
        jobs = yaml.safe_load(cast("dict[str, str]", cm["data"])["scrape.yaml"])["scrape_configs"]
    except yaml.YAMLError:
        msg = "invalid probe configuration"
        raise ValueError(msg) from None
    expected = expected_catalog(targets)
    endpoints = cast("dict[str, list[ProbeConfig]]", monitor["spec"])["endpoints"]
    monitor_ok = catalog_rows(endpoints, frozen=False) == expected
    frozen_ok = catalog_rows(jobs, frozen=True) == expected
    fresh = fresh_samples('probe_success{job="service-probes"}')
    wanted = Counter((service, url, pod) for service, url, _ in expected for pod in ready)
    observed = Counter(
        (r["metric"]["service_id"], r["metric"]["instance"], r["metric"]["pod"]) for r in fresh
    )
    failed = sum(float(r["value"][1]) != 1 for r in fresh)
    passed = (
        monitor_ok
        and frozen_ok
        and len(ready) == EXPECTED_EXPORTERS
        and wanted == observed
        and not failed
    )
    print(
        f"catalog={len(expected)} monitor_match={monitor_ok} frozen_match={frozen_ok} "
        f"ready_pods={len(ready)} fresh={len(fresh)} missing={(wanted - observed).total()} "
        f"extra={(observed - wanted).total()} unsuccessful={failed} accepted={passed}"
    )
    return 0 if passed else 1


def ip_hash(address: str) -> int:
    """Blackbox v0.29.0 prober/utils.go ipHash: FNV-1a over the four IPv4 bytes."""
    value = 2166136261
    for octet in IPv4Address(address).packed:
        value = ((value ^ octet) * 16777619) & 0xFFFFFFFF
    return value


def mapping_matches(
    service: dict[str, object], slices: list[EndpointSlice], address: str, *, gateway: bool
) -> bool:
    """Reject extra answers, stale ownership and a different node, even when HTTP is green."""
    name = "private-gateway-health-socrat-0" if gateway else "nfs-server"
    port = 18444 if gateway else 2049
    spec = cast("ServiceSpec", service["spec"])
    meta = cast("dict[str,str]", service["metadata"])
    if len(slices) != 1 or meta.get("deletionTimestamp") or meta["name"] != name:
        return False
    item = slices[0]
    info = item["metadata"]
    if (
        spec.get("selector")
        or spec["clusterIP"] != "None"
        or info.get("deletionTimestamp")
        or info["labels"]["kubernetes.io/service-name"] != name
        or item["addressType"] != "IPv4"
        or len(item["endpoints"] or []) != 1
    ):
        return False
    for ports in (spec["ports"], item["ports"]):
        if [(p["protocol"], p["port"]) for p in ports] != [("TCP", port)]:
            return False
    endpoint = item["endpoints"][0]
    conditions = endpoint.get("conditions", {})
    if (
        endpoint["addresses"] != [address]
        or conditions.get("ready") is False
        or conditions.get("terminating")
    ):
        return False
    if not gateway:
        return info["labels"].get("endpointslice.kubernetes.io/managed-by") == "storage-ansible"
    return (
        info["name"] == name
        and endpoint.get("nodeName") == "socrat-0"
        and conditions.get("ready") is True
        and info["labels"].get("endpointslice.kubernetes.io/managed-by") == "homelab"
        and info.get("ownerReferences")
        == [{"apiVersion": "v1", "kind": "Service", "name": name, "uid": meta["uid"]}]
    )


def address_audit(ready: set[str], *, gateway: bool) -> int:
    """Check owner address, live headless mapping and successful same-scrape IP hashes."""
    import yaml

    root = Path(__file__).resolve().parents[1]
    try:
        if gateway:
            config = yaml.safe_load((root / "charts/private-gateway/values.yaml").read_text())
            (address,) = (n["wgIP"] for n in config["nodes"] if n["nodeName"] == "socrat-0")
            name, ns, target, success = (
                "private-gateway-health-socrat-0",
                "syncthing",
                GATEWAY,
                GATEWAY_SELECTOR,
            )
        else:
            plays = yaml.safe_load((root / "ansible/playbooks/storage-nfs.yml").read_text())
            (address,) = (
                p["vars"]["nfs_server_ip"] for p in plays if "nfs_server_ip" in p.get("vars", {})
            )
            name, ns, target, success = "nfs-server", "storage", TARGET, SELECTOR
    except yaml.YAMLError:
        msg = "invalid owner configuration"
        raise ValueError(msg) from None
    service = kube("get", "service", name, "-o", "json", namespace=ns)
    slices = kube(
        "get",
        "endpointslice",
        "-l",
        f"kubernetes.io/service-name={name}",
        "-o",
        "json",
        namespace=ns,
    )
    mapping = mapping_matches(
        service, cast("list[EndpointSlice]", slices["items"]), address, gateway=gateway
    )
    hashes = success.replace("probe_success", "probe_ip_addr_hash")
    expr = (
        f"({hashes} == {ip_hash(address)}) and ({success} == 1) "
        f"and (timestamp({hashes}) == timestamp({success}))"
    )
    now = time.time()
    stamps = query(f"timestamp({success})", now)
    current = Counter(
        key(row) for row in stamps if 0 <= now - float(row["value"][1]) <= MAX_SAMPLE_AGE_SECONDS
    )
    matches = [
        row
        for row in query(expr, now)
        if key(row) in current and row["metric"]["instance"] == target
    ]
    passed = (
        mapping
        and len(ready) == EXPECTED_EXPORTERS
        and current == Counter(key(row) for row in matches)
        and {r["metric"]["pod"] for r in matches} == ready
        and len(matches) == EXPECTED_EXPORTERS
    )
    print(f"owner_mapping={mapping} same_scrape_matches={len(matches)} accepted={passed}")
    return 0 if passed else 1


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
    if target in ("gateway-address", "nfs-address"):
        return address_audit(ready, gateway=target == "gateway-address")
    if target == "catalog":
        return catalog(ready)
    gateway = target in (GATEWAY, GATEWAY_IP)
    selector = GATEWAY_SELECTOR if gateway else SELECTOR
    fresh = fresh_samples(selector)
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
    except (
        subprocess.SubprocessError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
    ) as exc:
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
    parser.add_argument(
        "--catalog",
        action="store_true",
        help="Check all scheduled targets against Git (requires PyYAML)",
    )
    parser.add_argument(
        "--address-audit",
        action="store_true",
        help="Verify headless ownership and scheduled destination hashes (requires PyYAML)",
    )
    args = parser.parse_args()
    if args.address_audit:
        if args.catalog or args.legacy_baseline:
            parser.error("--address-audit requires a single DNS target")
        sys.exit(cli("gateway-address" if args.gateway else "nfs-address"))
    if args.catalog:
        if args.gateway or args.legacy_baseline:
            parser.error("--catalog cannot be combined with single-target modes")
        sys.exit(cli("catalog"))
    dns, legacy = (GATEWAY, GATEWAY_IP) if args.gateway else (TARGET, LEGACY_TARGET)
    sys.exit(cli(legacy if args.legacy_baseline else dns))
