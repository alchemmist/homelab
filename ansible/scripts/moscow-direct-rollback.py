#!/usr/bin/env python3
"""HOME half of a pre-armed Moscow direct-owner rollback (does not grant sockets).

Use a private working directory and a pinned, independently reachable kubeconfig.
Capture while the serving Xray is healthy and the exact public template parked.
Rollback requires both child policies fenced and the separate node permit guard.
The node guard must revoke direct, verify CNI, CRI and socket release, and only
then admit Xray; this tool only reconciles the two Deployment replica counts.
"""

import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import time

DIRECT = ("traefik-moscow", "moscow-direct-owner")
OLD = ("vpn-transit", "vpn-transit")
K = ["kubectl", "--request-timeout=5s"]


def require(value, message):
    if not value:
        raise ValueError(message)


def get(target, kind="deployment"):
    ns, name = target
    return json.loads(
        subprocess.check_output(
            K + ["-n", ns, "get", kind, name, "-o", "json"], timeout=8
        )
    )


def record(t, o):
    ns, name = t
    meta = o["metadata"]
    spec = copy.deepcopy(o["spec"])
    count = spec.pop("replicas")
    pod = spec["template"]["spec"]
    (c,) = pod["containers"]
    vol = {v["name"]: v for v in pod["volumes"]}
    require(
        meta["namespace"] == ns
        and meta["name"] == name
        and count in (0, 1)
        and not meta.get("deletionTimestamp"),
        "unexpected object",
    )
    require(
        pod["hostNetwork"]
        and pod["automountServiceAccountToken"] is False
        and pod["nodeSelector"]["kubernetes.io/hostname"] == "socrat-4"
        and spec["strategy"]["type"] == "Recreate",
        "not the fenced single-node workload",
    )
    command, mount, targetpath = (
        (
            ["/run/vpn-direct-gate"],
            "/run/vpn-direct-gate",
            "/usr/local/libexec/vpn-direct-gate",
        )
        if t == DIRECT
        else (
            ["/run/relay-gate"],
            "/run/relay-gate",
            "/usr/local/libexec/vpn-transit-gate",
        )
    )
    require(
        c["command"] == command
        and vol["gate"]["hostPath"] == {"path": targetpath, "type": "File"}
        and vol["owner"]["hostPath"]
        == {"path": "/var/lib/homelab-vpn-transit/port-owner", "type": "Directory"},
        "wrong boot guard",
    )
    mounts = {v["name"]: (v["mountPath"], v.get("readOnly")) for v in c["volumeMounts"]}
    require(
        mounts["gate"] == (mount, True) and mounts["owner"] == ("/run/vpn-owner", True),
        "guard mount not read-only",
    )
    if t == DIRECT:
        require(
            c["name"] == "direct"
            and "--entrypoints.sharedweb.address=91.189.82.238:443/tcp" in c["args"],
            "not the public candidate",
        )
    else:
        require(
            t == OLD
            and c["name"] == "relay"
            and vol["user-config"]["configMap"]["name"]
            == "vpn-transit-local-a775c190817e",
            "not the reviewed local-web rollback",
        )
    digest = hashlib.sha256(
        json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {"uid": meta["uid"], "specSHA256": digest}


def fences():
    for child in (DIRECT[0], OLD[0]):
        a = get(("argocd", child), "applications.argoproj.io")
        require(
            "automated" not in a["spec"]["syncPolicy"]
            and not a.get("operation")
            and a["status"].get("operationState", {}).get("phase") != "Running",
            "child automation or operation active",
        )


def scale(t, saved, n, apply):
    for attempt in range(3):
        fences()
        o = get(t)
        require(saved == record(t, o), "Deployment identity or template drift")
        old = o["spec"]["replicas"]
        m = o["metadata"]
        if old == n:
            return
        patch = [
            {"op": "test", "path": "/metadata/uid", "value": m["uid"]},
            {
                "op": "test",
                "path": "/metadata/resourceVersion",
                "value": m["resourceVersion"],
            },
            {"op": "test", "path": "/spec/replicas", "value": old},
            {"op": "replace", "path": "/spec/replicas", "value": n},
        ]
        cmd = K + [
            "-n",
            t[0],
            "patch",
            "deployment",
            t[1],
            "--type=json",
            "-p",
            json.dumps(patch),
        ]
        if not apply:
            cmd.append("--dry-run=server")
        p = subprocess.run(cmd, capture_output=True, timeout=8)
        if p.returncode == 0:
            return
        if attempt == 2:
            raise RuntimeError("CAS not accepted")


def rollback(baseline):
    fences()
    for t in (DIRECT, OLD):
        require(baseline[t[1]] == record(t, get(t)), "stale rollback baseline")
    scale(DIRECT, baseline[DIRECT[1]], 0, True)
    end = time.monotonic() + 35
    while True:
        o = get(DIRECT)
        require(
            record(DIRECT, o) == baseline[DIRECT[1]] and o["spec"]["replicas"] == 0,
            "withdrawal changed",
        )
        s = o.get("status", {})
        pods = json.loads(
            subprocess.check_output(
                K
                + [
                    "-n",
                    DIRECT[0],
                    "get",
                    "pods",
                    "-l",
                    "app.kubernetes.io/name=moscow-direct-owner",
                    "-o",
                    "json",
                ],
                timeout=8,
            )
        )["items"]
        if (
            not pods
            and s.get("observedGeneration") == o["metadata"]["generation"]
            and s.get("replicas", 0) == 0
        ):
            break
        if time.monotonic() > end:
            raise RuntimeError("withdrawal not confirmed")
        time.sleep(0.5)
    scale(OLD, baseline[OLD[1]], 1, True)
    print(
        "candidate withdrawn; gated Xray requested. Node release/permit and external payload controls separate."
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["capture", "rollback"])
    p.add_argument("file", type=Path)
    a = p.parse_args()
    if a.action == "capture":
        records = {}
        for t, count in ((DIRECT, 0), (OLD, 1)):
            o = get(t)
            require(
                o["spec"]["replicas"] == count
                and o["status"].get("readyReplicas", 0) == count
                and o["status"]["observedGeneration"] == o["metadata"]["generation"],
                "unexpected baseline status",
            )
            records[t[1]] = record(t, o)
        with a.file.open("x") as out:
            json.dump(records, out)
    else:
        rollback(json.loads(a.file.read_text()))


if __name__ == "__main__":
    main()
