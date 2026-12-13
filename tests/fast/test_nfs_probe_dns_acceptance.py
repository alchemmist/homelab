"""Exercise the NFS cutover gate without a cluster or storage traffic."""

import importlib.util
from pathlib import Path
from typing import TypedDict

import pytest


class _Sample(TypedDict):
    metric: dict[str, str]
    value: list[float | str]


class _Job(TypedDict, total=False):
    path: str
    job_name: str
    metrics_path: str
    params: dict[str, list[str]]
    relabelings: list[dict[str, str]]
    relabel_configs: list[dict[str, str]]


PATH = Path(__file__).resolve().parents[2] / "scripts/check-nfs-probe-dns.py"
SPEC = importlib.util.spec_from_file_location("check_nfs_probe_dns", PATH)
assert SPEC is not None
assert SPEC.loader is not None
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
DNS = CHECK.TARGET
IP = CHECK.LEGACY_TARGET
NOW = 1000
OBSERVER_UNAVAILABLE = 2


@pytest.mark.parametrize(
    ("samples", "deleting", "expected"),
    [
        ([("a", DNS, 1, 0), ("b", DNS, 1, 30)], False, 0),
        ([("a", IP, 1, 0), ("b", IP, 1, 0)], False, 1),
        ([("a", DNS, 1, 31), ("b", DNS, 1, 0)], False, 1),
        ([("a", DNS, 1, -1), ("b", DNS, 1, 0)], False, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 0, 0)], False, 1),
        ([("a", DNS, 1, 0), ("old", DNS, 1, 0)], False, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 1, 0)], True, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 1, 0), ("a", IP, 1, 0)], False, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 1, 0), ("a", IP, 1, 31)], False, 0),
    ],
)
@pytest.mark.parametrize("gateway", [False, True])
def test_acceptance(
    monkeypatch: pytest.MonkeyPatch,
    samples: list[tuple[str, str, int, int]],
    *,
    gateway: bool,
    deleting: bool,
    expected: int,
) -> None:
    """Accept only the current pod pair with fresh successful DNS samples."""
    selector = CHECK.GATEWAY_SELECTOR if gateway else CHECK.SELECTOR
    dns, ip = (CHECK.GATEWAY, CHECK.GATEWAY_IP) if gateway else (DNS, IP)
    labels = {"node": "socrat-0", "service_group": "syncthing"} if gateway else {}
    pods = [
        {
            "metadata": {
                "name": p,
                **({"deletionTimestamp": "pending"} if deleting and p == "b" else {}),
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        for p in ("a", "b")
    ]
    monkeypatch.setattr(CHECK, "kube", lambda *_: {"items": pods})
    monkeypatch.setattr(CHECK.time, "time", lambda: NOW)

    def query(expr: str, instant: float) -> list[dict[str, object]]:
        assert instant == NOW
        timestamp = expr == f"timestamp({selector})"
        assert timestamp or expr == selector
        return [
            {
                "metric": {
                    "pod": pod,
                    "instance": dns if instance == DNS else ip,
                    **labels,
                    **({} if timestamp else {"__name__": "probe_success"}),
                },
                "value": [instant, str(NOW - age if timestamp else value)],
            }
            for pod, instance, value, age in samples
        ]

    monkeypatch.setattr(CHECK, "query", query)
    assert CHECK.main(dns) == expected
    legacy_accepted = all(instance == IP for _, instance, _, _ in samples) and not deleting
    assert CHECK.main(ip) == (0 if legacy_accepted else 1)
    if gateway:
        labels["node"] = "socrat-1"
        assert CHECK.main(dns) == 1
        assert CHECK.main(ip) == 1


def test_observer_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An upstream read error is not an observed probe failure."""

    def unavailable(*_: str) -> None:
        raise CHECK.subprocess.CalledProcessError(1, "kubectl")

    monkeypatch.setattr(CHECK, "kube", unavailable)
    assert CHECK.cli() == OBSERVER_UNAVAILABLE
    assert "probe_status=unknown" in capsys.readouterr().err


def test_malformed_observation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Treat a JSON array from kubectl as an unavailable observation."""
    monkeypatch.setattr(CHECK.subprocess, "check_output", lambda *_args, **_kwargs: b"[]")
    assert CHECK.cli() == OBSERVER_UNAVAILABLE
    assert "probe_status=unknown observation_error=TypeError" in capsys.readouterr().err


@pytest.mark.parametrize(
    "fault", ["none", "duplicate", "wrong_pod", "failed", "wrong_module", "old_route", "missing"]
)
def test_catalog_requires_exact_pairs_and_both_sources(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Use Git targets as fixture input and independently perturb each layer."""
    import yaml

    targets = yaml.safe_load((PATH.parents[1] / "charts/monitoring-k3s/values.yaml").read_text())[
        "serviceProbes"
    ]["targets"]
    endpoints: list[_Job] = []
    jobs: list[_Job] = []
    samples: list[_Sample] = []
    for i, t in enumerate(targets):
        name = t["id"]
        params = {"target": [t["url"]], "module": [t["module"]]}
        endpoints.append(
            {
                "path": "/probe",
                "params": params,
                "relabelings": [{"targetLabel": "service_id", "replacement": name}],
            }
        )
        jobs.append(
            {
                "job_name": f"serviceMonitor/{CHECK.NS}/monitoring-service-probes/{i}",
                "metrics_path": "/probe",
                "params": dict(params),
                "relabel_configs": [{"target_label": "service_id", "replacement": name}],
            }
        )
        samples.extend(
            {
                "metric": {"pod": pod, "service_id": name, "instance": t["url"]},
                "value": [NOW, "1"],
            }
            for pod in ("a", "b")
        )
    if fault == "duplicate":
        samples.append(samples[0])
    if fault == "wrong_pod":
        samples[0]["metric"]["pod"] = "b"
    if fault == "failed":
        samples[0]["value"][1] = "0"
    if fault == "wrong_module":
        endpoints[0]["params"]["module"] = ["unexpected"]
    if fault == "old_route":
        jobs[0]["params"]["target"] = [CHECK.GATEWAY_IP]
    if fault == "missing":
        samples.pop()
    sources = {
        "servicemonitor": {"spec": {"endpoints": endpoints}},
        "cm": {"data": {"scrape.yaml": yaml.safe_dump({"scrape_configs": jobs})}},
    }
    monkeypatch.setattr(CHECK, "kube", lambda _, kind, *args: sources[kind])
    monkeypatch.setattr(CHECK, "fresh_samples", lambda _: samples)
    assert CHECK.catalog({"a", "b"}) == (0 if fault == "none" else 1)


def test_no_new_ip_exception() -> None:
    """A new literal dial target is not an edge witness by default."""
    with pytest.raises(ValueError, match="internal probe address"):
        CHECK.expected_catalog([{"id": "other", "url": CHECK.GATEWAY_IP, "module": "http_2xx"}])


@pytest.mark.parametrize(
    ("address", "digest"), [("10.250.0.1", 3024941786), ("192.168.0.23", 2779635720)]
)
def test_exporter_hash(address: str, digest: int) -> None:
    """Use observed v0.29.0 values, not hashes of textual addresses."""
    assert CHECK.ip_hash(address) == digest


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "node",
        "address",
        "owner",
        "second_slice",
        "terminating",
        "unready",
        "port",
        "selector",
    ],
)
def test_gateway_mapping(fault: str) -> None:
    """A responding gateway on another host must not satisfy the socrat-0 check."""
    name = "private-gateway-health-socrat-0"
    expected = "10.250.0.1"
    ports = [{"protocol": "TCP", "port": 18444}]
    spec: dict[str, object] = {"clusterIP": "None", "ports": ports}
    service = {
        "metadata": {"name": name, "uid": "current"},
        "spec": spec,
    }
    owner = {"apiVersion": "v1", "kind": "Service", "name": name, "uid": "current"}
    conditions = {"ready": True}
    endpoint = {"addresses": [expected], "nodeName": "socrat-0", "conditions": conditions}
    item = {
        "metadata": {
            "name": name,
            "ownerReferences": [owner],
            "labels": {
                "kubernetes.io/service-name": name,
                "endpointslice.kubernetes.io/managed-by": "homelab",
            },
        },
        "addressType": "IPv4",
        "ports": ports,
        "endpoints": [endpoint],
    }
    if fault == "node":
        endpoint["nodeName"] = "socrat-1"
    if fault == "address":
        endpoint["addresses"] = ["10.250.0.3"]
    if fault == "owner":
        owner["uid"] = "previous"
    if fault == "terminating":
        conditions["terminating"] = True
    if fault == "unready":
        conditions["ready"] = False
    if fault == "port":
        item["ports"] = [{"protocol": "TCP", "port": 18443}]
    if fault == "selector":
        spec["selector"] = {"app": "gateway"}
    slices = [item, item] if fault == "second_slice" else [item]
    assert CHECK.mapping_matches(service, slices, expected, gateway=True) == (fault == "none")
