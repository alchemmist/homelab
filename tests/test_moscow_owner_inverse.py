"""The offline inverse may undo exactly two known changes, never template drift."""

import copy
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "inverse",
    Path(__file__).resolve().parents[1] / "ansible/scripts/moscow-owner-inverse.py",
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def pair(n):
    ports = [{"protocol": "TCP", "name": "health", "containerPort": 19090}]
    base = {
        "metadata": {
            "uid": "u",
            "resourceVersion": "7",
            "generation": 1,
            "name": n,
            "namespace": n,
        },
        "status": {"observedGeneration": 1, "readyReplicas": 1},
        "spec": {
            "replicas": 1,
            "strategy": {"type": "Recreate"},
            "template": {
                "spec": {
                    "nodeSelector": {"kubernetes.io/hostname": "socrat-4"},
                    "hostNetwork": n == m.RELAY,
                    "containers": [{"ports": ports}],
                }
            },
        },
    }
    saved = m.capture(n, copy.deepcopy(base))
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
def test_inverse(name):
    saved, live = pair(name)
    patch = m.inverse(name, saved, live)
    assert [p["op"] for p in patch] == ["test", "test", "test", "replace"]
    assert patch[1]["value"] == "7" and patch[2]["path"] == patch[3]["path"]
    assert patch[3]["value"] == (
        1
        if name == m.RELAY
        else saved["spec"]["template"]["spec"]["containers"][0]["ports"]
    )


@pytest.mark.parametrize(
    "kind",
    [
        "uid",
        "image",
        "other-host",
        "extra-port",
        "duplicate",
        "missing",
        "already-serving",
    ],
)
def test_drift_fails_closed(kind):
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
        ports.append(dict(ports[-1], hostPort=19090))
    elif kind == "duplicate":
        ports[-1] = ports[-2]
    elif kind == "missing":
        ports.pop()
    else:
        live["spec"]["replicas"] = 1
    with pytest.raises(ValueError):
        m.inverse(name, saved, live)
