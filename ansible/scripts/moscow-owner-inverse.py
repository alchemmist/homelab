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


def require(ok, message):
    if not ok:
        raise ValueError(message)


def get(name):
    return json.loads(
        subprocess.check_output(
            K + ["-n", name, "get", "deployment", name, "-o", "json"], timeout=9
        )
    )


def capture(name, obj):
    meta, spec = obj["metadata"], obj["spec"]
    pod = spec["template"]["spec"]
    require(
        meta["name"] == meta["namespace"] == name
        and spec["replicas"] == 1
        and spec["strategy"]["type"] == "Recreate"
        and pod["nodeSelector"]["kubernetes.io/hostname"] == "socrat-4",
        "unexpected deployment",
    )
    require(
        obj["status"].get("readyReplicas") == 1
        and obj["status"].get("observedGeneration") == meta["generation"],
        "baseline not ready",
    )
    require(
        bool(pod.get("hostNetwork")) == (name == RELAY) and len(pod["containers"]) == 1,
        "unexpected network/containers",
    )
    require(
        not any("hostPort" in p for p in pod["containers"][0]["ports"]),
        "baseline has hostPorts",
    )
    return {"uid": meta["uid"], "spec": spec}


def inverse(name, saved, live):
    expected = copy.deepcopy(saved["spec"])
    path = "/spec/replicas"
    old, new = 0, 1
    if name == FRONT:
        path = "/spec/template/spec/containers/0/ports"
        new = expected["template"]["spec"]["containers"][0]["ports"]
        old = live["spec"]["template"]["spec"]["containers"][0]["ports"]
        extra = [
            {"protocol": proto, "containerPort": dest, "hostPort": src, "hostIP": HOST}
            for proto, pairs in BINDINGS.items()
            for src, dest in pairs
        ]
        require(
            old[: len(new)] == new
            and len(old) == len(new) + len(extra)
            and all(p in old[len(new) :] for p in extra),
            "not exact candidate bindings",
        )
        expected["template"]["spec"]["containers"][0]["ports"] = old
    else:
        require(name == RELAY, "unknown owner")
        expected["replicas"] = 0
    m = live["metadata"]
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


def main():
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
        patch = json.dumps(inverse(n, json.loads(a.baseline.read_text())[n], get(n)))
        subprocess.run(
            K
            + [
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
