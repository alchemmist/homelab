#!/usr/bin/env python3
"""Prepare/validate minimal inverse deployment patches. Never writes to the cluster.

Capture while the stable owner is healthy. During a fenced rollback, materialize
one resourceVersion-tested inverse at a time. A patch is NOT permission to run
it: release, watchdog/coordinator fences and independent probes remain required.
"""

import argparse
import copy
import json
import subprocess
from pathlib import Path

HOST = "91.189.82.238"
BINDINGS = {
    "TCP": [(80, 8080), (443, 10443), (32053, 32053), (32083, 32083), (32084, 32084)],
    "UDP": [(443, 8443), (32085, 32085), (32086, 32086)],
}
K = ["kubectl", "--context=Socrat", "--request-timeout=6s"]
FRONT, RELAY = "traefik-moscow", "vpn-transit"


def view(target: object) -> dict[str, object]:
    """Narrow an untrusted workloads-JSON object or refuse the snapshot."""
    if not isinstance(target, dict):
        unexpected = "expected a JSON object"
        raise TypeError(unexpected)
    return target


def entries(target: object) -> list[object]:
    """Narrow an untrusted workloads-JSON array or refuse the snapshot."""
    if not isinstance(target, list):
        unexpected = "expected a JSON array"
        raise TypeError(unexpected)
    return target


def require(ok: object, message: str) -> None:
    """Abort the capture/inverse step unless its reviewed invariant holds."""
    if not ok:
        raise ValueError(message)


def get(name: str) -> dict[str, object]:
    """Return the live deployment object of the named owner."""
    payload: object = json.loads(
        subprocess.check_output(
            [*K, "-n", name, "get", "deployment", name, "-o", "json"], timeout=9
        )
    )
    return view(payload)


def capture(name: str, obj: dict[str, object]) -> dict[str, object]:
    """Return the reviewed baseline identity and spec of the stable owner."""
    meta = view(obj["metadata"])
    spec = view(obj["spec"])
    pod = view(view(spec["template"])["spec"])
    strategy = view(spec["strategy"])
    node_selector = view(pod["nodeSelector"])
    require(
        meta["name"] == meta["namespace"] == name
        and spec["replicas"] == 1
        and strategy["type"] == "Recreate"
        and node_selector["kubernetes.io/hostname"] == "socrat-4",
        "unexpected deployment",
    )
    status = view(obj["status"])
    require(
        status.get("readyReplicas") == 1 and status.get("observedGeneration") == meta["generation"],
        "baseline not ready",
    )
    containers = entries(pod["containers"])
    require(
        bool(pod.get("hostNetwork")) == (name == RELAY) and len(containers) == 1,
        "unexpected network/containers",
    )
    ports = entries(view(containers[0])["ports"])
    require(
        not any("hostPort" in view(p) for p in ports),
        "baseline has hostPorts",
    )
    return {"uid": meta["uid"], "spec": spec}


def inverse(
    name: str, saved: dict[str, object], live: dict[str, object]
) -> list[dict[str, object]]:
    """Build the single resourceVersion-tested inverse patch for the owner."""
    expected = copy.deepcopy(view(saved["spec"]))
    path = "/spec/replicas"
    old: object = 0
    new: object = 1
    if name == FRONT:
        path = "/spec/template/spec/containers/0/ports"
        exp_pod = view(view(expected["template"])["spec"])
        exp_first = view(entries(exp_pod["containers"])[0])
        new = exp_first["ports"]
        live_pod = view(view(live["spec"])["template"])["spec"]
        old = view(entries(view(live_pod)["containers"])[0])["ports"]
        new_ports = entries(new)
        old_ports = entries(old)
        extra: list[dict[str, object]] = [
            {"protocol": proto, "containerPort": dest, "hostPort": src, "hostIP": HOST}
            for proto, pairs in BINDINGS.items()
            for src, dest in pairs
        ]
        require(
            old_ports[: len(new_ports)] == new_ports
            and len(old_ports) == len(new_ports) + len(extra)
            and all(p in old_ports[len(new_ports) :] for p in extra),
            "not exact candidate bindings",
        )
        exp_first["ports"] = old
    else:
        require(name == RELAY, "unknown owner")
        expected["replicas"] = 0
    m = view(live["metadata"])
    require(
        m["uid"] == saved["uid"]
        and m["name"] == m["namespace"] == name
        and live["spec"] == expected,
        "identity or deployment drift",
    )
    return [
        {"op": "test", "path": "/metadata/uid", "value": saved["uid"]},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": m["resourceVersion"],
        },
        {"op": "test", "path": path, "value": old},
        {"op": "replace", "path": path, "value": new},
    ]


def main() -> None:
    """Capture the stable owner baseline or dry-run one inverse patch."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["capture", FRONT, RELAY])
    p.add_argument("baseline", type=Path)
    a = p.parse_args()
    if a.action == "capture":
        baseline = {n: capture(n, get(n)) for n in (FRONT, RELAY)}
        with a.baseline.open("x") as out:
            json.dump(baseline, out)
    else:
        n = a.action
        doc = view(json.loads(a.baseline.read_text()))
        patch = json.dumps(inverse(n, view(doc[n]), get(n)))
        subprocess.run(
            [
                *K,
                "-n",
                n,
                "patch",
                "deployment",
                n,
                "--type=json",
                "-p",
                patch,
                "--dry-run=server",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=9,
        )
        print(patch)


if __name__ == "__main__":
    main()
