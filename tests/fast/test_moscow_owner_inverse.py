"""The offline inverse may undo exactly two known changes, never template drift."""

import copy
import importlib.util
from pathlib import Path
from typing import NotRequired, TypedDict, cast

import pytest

spec = importlib.util.spec_from_file_location(
    "inverse",
    Path(__file__).resolve().parents[2] / "ansible/scripts/moscow-owner-inverse.py",
)
if spec is None or spec.loader is None:
    failure = "owner inverse helper missing for test"
    raise SystemExit(failure)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Port(TypedDict, total=False):
    """One container port of the fixture owner, host fields only after capture."""

    protocol: str
    name: str
    containerPort: int
    hostPort: int
    hostIP: str


class Container(TypedDict):
    """The single fixture container of the owner deployment."""

    ports: list[Port]
    image: NotRequired[str]


class PodSpec(TypedDict):
    """The pod template spec of the fixture owner deployment."""

    nodeSelector: dict[str, str]
    hostNetwork: bool
    containers: list[Container]


class Template(TypedDict):
    """The pod template of the fixture owner deployment."""

    spec: PodSpec


class Spec(TypedDict):
    """The spec of the fixture owner deployment."""

    replicas: int
    strategy: dict[str, str]
    template: Template


class Metadata(TypedDict):
    """The identity metadata of the fixture owner deployment."""

    uid: str
    resourceVersion: str
    generation: int
    name: str
    namespace: str


class Status(TypedDict):
    """The readiness status of the fixture owner deployment."""

    observedGeneration: int
    readyReplicas: int


class Deployment(TypedDict):
    """One fixture twin of the captured owner deployment."""

    metadata: Metadata
    status: Status
    spec: Spec


class SavedView(TypedDict):
    """The capture's reviewed baseline identity and spec."""

    uid: str
    spec: Spec


class DriftCase(TypedDict):
    """The parameterized expectation of one drift kind."""

    name: str
    message: NotRequired[str]


DRIFT_MESSAGES = {
    "uid": "identity or deployment drift",
    "image": "identity or deployment drift",
    "other-host": "not exact candidate bindings",
    "extra-port": "not exact candidate bindings",
    "duplicate": "not exact candidate bindings",
    "missing": "not exact candidate bindings",
    "already-serving": "identity or deployment drift",
}


def pair(n: str) -> tuple[SavedView, Deployment]:
    """Build the captured baseline and drifted live twin for one owner name."""
    ports: list[Port] = [{"protocol": "TCP", "name": "health", "containerPort": 19090}]
    base = Deployment(
        metadata=Metadata(
            uid="u",
            resourceVersion="7",
            generation=1,
            name=n,
            namespace=n,
        ),
        status=Status(observedGeneration=1, readyReplicas=1),
        spec=Spec(
            replicas=1,
            strategy={"type": "Recreate"},
            template=Template(
                spec=PodSpec(
                    nodeSelector={"kubernetes.io/hostname": "socrat-4"},
                    hostNetwork=n == m.RELAY,
                    containers=[Container(ports=ports)],
                )
            ),
        ),
    )
    saved = cast(
        "SavedView",
        m.capture(n, cast("dict[str, object]", copy.deepcopy(base))),
    )
    if n == m.FRONT:
        ports.extend(
            {"protocol": proto, "containerPort": dst, "hostPort": src, "hostIP": m.HOST}
            for proto, items in m.BINDINGS.items()
            for src, dst in items
        )
    else:
        base["spec"]["replicas"] = 0
    return saved, base


@pytest.mark.parametrize("name", [m.FRONT, m.RELAY])
def test_inverse(name: str) -> None:
    """The inverse restores only the reviewed owner change, tested before replace."""
    saved, live = pair(name)
    patch = m.inverse(
        name,
        cast("dict[str, object]", saved),
        cast("dict[str, object]", copy.deepcopy(live)),
    )
    assert [p["op"] for p in patch] == ["test", "test", "test", "replace"]
    assert patch[1]["value"] == "7"
    assert patch[2]["path"] == patch[3]["path"]
    assert patch[3]["value"] == (
        1 if name == m.RELAY else saved["spec"]["template"]["spec"]["containers"][0]["ports"]
    )


@pytest.mark.parametrize("kind", sorted(DRIFT_MESSAGES))
def test_drift_fails_closed(kind: str) -> None:
    """Any other drift from the reviewed baseline is refused, never templated."""
    name = m.RELAY if kind == "already-serving" else m.FRONT
    saved, live = pair(name)
    container = live["spec"]["template"]["spec"]["containers"][0]
    ports = container["ports"]
    if kind == "uid":
        live["metadata"]["uid"] = "another"
    elif kind == "image":
        container["image"] = "other-image"
    elif kind == "other-host":
        ports[-1]["hostIP"] = "127.0.0.1"
    elif kind == "extra-port":
        ports.append(cast("Port", dict(ports[-1], hostPort=19090)))
    elif kind == "duplicate":
        ports[-1] = ports[-2]
    elif kind == "missing":
        ports.pop()
    else:
        live["spec"]["replicas"] = 1
    with pytest.raises(ValueError, match="^" + DRIFT_MESSAGES[kind] + "$"):
        m.inverse(name, cast("dict[str, object]", saved), cast("dict[str, object]", live))
