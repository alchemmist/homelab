"""Keep every rendered NetBird named port resolvable to a concrete container port.

Kubernetes resolves a Service ``targetPort`` or a probe port that names a port by
looking it up in the selected pod's container port list. A named port carrying no
number resolves to no port at all: traffic is never forwarded and the probe can never
succeed. This chart keeps its resources as literal data, so a number can disappear
from a port entry with no chart-level failure, and ``helm lint`` stays green.

This guard lives in the medium suite on purpose: the fast suite is not scheduled in the
quality graph (see ci/quality/local-checks.json), so a check placed there never runs in
CI. The medium suite is the graph's Integration tests node and is where this runs.
"""

from __future__ import annotations

import subprocess
from functools import cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "netbird"
VALUES = ROOT / "deploy" / "netbird" / "values.yaml"
NAMESPACE = "netbird-pilot"
HTTP_NUMBER = 80
MIN_RESOLVED_TARGETS = 2
KUBE_VERSION = "1.36.0"

WORKLOAD_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet"})
Doc = dict[str, object]


@cache
def _docs() -> list[Doc]:
    """Render the deployed NetBird release the way the manifest gate does."""
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "netbird",
            str(CHART),
            "--kube-version",
            KUBE_VERSION,
            "--namespace",
            NAMESPACE,
            "--values",
            str(VALUES),
        ],
        text=True,
    )
    return [item for item in yaml.safe_load_all(rendered) if isinstance(item, dict)]


def _sub(holder: Doc, key: str) -> Doc:
    value = holder[key]
    assert isinstance(value, dict)
    return value


def _list(holder: Doc, key: str) -> list[object]:
    value = holder.get(key, [])
    assert isinstance(value, list)
    return value


def _pod_spec(workload: Doc) -> Doc:
    return _sub(_sub(_sub(workload, "spec"), "template"), "spec")


def _labels(workload: Doc) -> dict[str, object]:
    template = _sub(_sub(workload, "spec"), "template")
    return _sub(_sub(template, "metadata"), "labels")


def _containers(workload: Doc) -> list[Doc]:
    pod = _pod_spec(workload)
    return [item for item in _list(pod, "containers") if isinstance(item, dict)]


def _ports(container: Doc) -> list[Doc]:
    return [item for item in _list(container, "ports") if isinstance(item, dict)]


def _named_ports(workload: Doc) -> dict[str, object]:
    """Map each advertised port name to its declared number, which may be missing."""
    named: dict[str, object] = {}
    for container in _containers(workload):
        for port in _ports(container):
            name = port.get("name")
            if isinstance(name, str):
                assert name not in named, f"duplicate Pod port name: {name}"

                named[name] = port.get("containerPort")
    return named


def _workloads(docs: list[Doc]) -> dict[tuple[str, str], Doc]:
    found: dict[tuple[str, str], Doc] = {}
    for doc in docs:
        if doc["kind"] in WORKLOAD_KINDS:
            metadata = _sub(doc, "metadata")
            found[(str(metadata.get("namespace", NAMESPACE)), str(metadata["name"]))] = doc
    return found


def test_dashboard_and_server_advertise_http_with_a_number() -> None:
    """Both Services depend on their workloads advertising http=80."""
    workloads = _workloads(_docs())
    for name in ("dashboard", "server"):
        named = _named_ports(workloads[(NAMESPACE, name)])
        assert named.get("http") == HTTP_NUMBER, (
            f"{name} must declare http={HTTP_NUMBER}, got {named}"
        )


def test_every_service_target_port_resolves_in_the_selected_workload() -> None:
    """A named targetPort that matches no numbered container port forwards nowhere."""
    docs = _docs()
    workloads = _workloads(docs)
    resolved = 0
    for doc in docs:
        if doc["kind"] != "Service":
            continue
        metadata = _sub(doc, "metadata")
        spec = _sub(doc, "spec")
        selector = spec.get("selector")
        service_name = str(metadata["name"])
        if not isinstance(selector, dict):
            """Selectorless Services here are served by hand-written Endpoints."""
            assert any(
                item["kind"] == "Endpoints"
                and _sub(item, "metadata")["name"] == service_name
                and _sub(item, "metadata").get("namespace", NAMESPACE)
                == metadata.get("namespace", NAMESPACE)
                for item in docs
            ), f"{service_name} has neither a selector nor Endpoints"
            continue
        matched = [
            workload
            for (namespace, _), workload in workloads.items()
            if namespace == str(metadata.get("namespace", NAMESPACE))
            and all(_labels(workload).get(k) == v for k, v in selector.items())
        ]
        assert len(matched) == 1, f"{service_name} selects {len(matched)} workloads"
        named = _named_ports(matched[0])
        for port in [item for item in _list(spec, "ports") if isinstance(item, dict)]:
            target = port.get("targetPort")
            if not isinstance(target, str):
                continue
            assert target in named, f"{service_name} targets {target!r}, which is not advertised"
            assert named[target] is not None, (
                f"{service_name} targets {target!r}, which has no containerPort"
            )
            resolved += 1
    assert resolved >= MIN_RESOLVED_TARGETS, (
        f"expected the dashboard and server http targets, resolved {resolved}"
    )


def test_every_probe_port_resolves_in_its_own_container() -> None:
    """Named HTTP and TCP probe ports resolve in the probed container."""
    for workload in _workloads(_docs()).values():
        workload_name = str(_sub(workload, "metadata")["name"])
        for container in _containers(workload):
            named = {p.get("name"): p.get("containerPort") for p in _ports(container)}
            for key, value in container.items():
                if not key.endswith("Probe") or not isinstance(value, dict):
                    continue
                getter = value.get("httpGet") or value.get("tcpSocket")
                if not isinstance(getter, dict) or "port" not in getter:
                    continue
                port = getter["port"]
                label = f"{workload_name}/{container.get('name')}/{key}"
                if isinstance(port, str):
                    assert isinstance(named.get(port), int), (
                        f"{label} probes {port!r}, which has no port in this container"
                    )
