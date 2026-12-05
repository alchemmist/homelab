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
import subprocess
import time
from pathlib import Path

DIRECT = ("traefik-moscow", "moscow-direct-owner")
OLD = ("vpn-transit", "vpn-transit")
K = ["kubectl", "--request-timeout=5s"]
CAS_ATTEMPTS = 3
MSG_NOT_A_MAPPING = "witness document is not a mapping"


def view(obj: object) -> dict[str, object]:
    """Runtime narrowing of an untrusted decoded document to a mapping."""
    if not isinstance(obj, dict):
        raise TypeError(MSG_NOT_A_MAPPING)
    return obj


def entries(obj: object) -> list[object]:
    """Runtime narrowing of an untrusted decoded document to a list."""
    if not isinstance(obj, list):
        raise TypeError(MSG_NOT_A_MAPPING)
    return obj


def require(value: object, message: str) -> None:
    """Abort unless the reviewed precondition holds."""
    if not value:
        raise ValueError(message)


def get(target: tuple[str, str], kind: str = "deployment") -> dict[str, object]:
    """Return one decoded reviewed cluster object."""
    ns, name = target
    return view(
        json.loads(
            subprocess.check_output([*K, "-n", ns, "get", kind, name, "-o", "json"], timeout=8)
        )
    )


def record(t: tuple[str, str], o: dict[str, object]) -> dict[str, object]:
    """Verify the fenced single-node workload shape and return its identity."""
    ns, name = t
    meta = view(o["metadata"])
    spec = copy.deepcopy(view(o["spec"]))
    count = spec.pop("replicas")
    pod = view(view(spec["template"])["spec"])
    (child,) = entries(pod["containers"])
    c = view(child)
    vol = {view(v)["name"]: view(v) for v in entries(pod["volumes"])}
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
        and view(pod["nodeSelector"])["kubernetes.io/hostname"] == "socrat-4"
        and view(spec["strategy"])["type"] == "Recreate",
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
        and view(vol["gate"])["hostPath"] == {"path": targetpath, "type": "File"}
        and view(vol["owner"])["hostPath"]
        == {"path": "/var/lib/homelab-vpn-transit/port-owner", "type": "Directory"},
        "wrong boot guard",
    )
    mounts = {
        view(v)["name"]: (view(v)["mountPath"], view(v).get("readOnly"))
        for v in entries(c["volumeMounts"])
    }
    require(
        mounts["gate"] == (mount, True) and mounts["owner"] == ("/run/vpn-owner", True),
        "guard mount not read-only",
    )
    if t == DIRECT:
        require(
            c["name"] == "direct"
            and "--entrypoints.sharedweb.address=91.189.82.238:443/tcp" in entries(c["args"]),
            "not the public candidate",
        )
    else:
        require(
            t == OLD
            and c["name"] == "relay"
            and view(view(vol["user-config"])["configMap"])["name"]
            == "vpn-transit-local-a775c190817e",
            "not the reviewed local-web rollback",
        )
    digest = hashlib.sha256(
        json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {"uid": meta["uid"], "specSHA256": digest}


def fences() -> None:
    """Require both child Argo CD applications to stay fenced from automation."""
    for child in (DIRECT[0], OLD[0]):
        a = get(("argocd", child), "applications.argoproj.io")
        require(
            "automated" not in view(view(a["spec"])["syncPolicy"])
            and not a.get("operation")
            and view(view(a["status"]).get("operationState", {})).get("phase") != "Running",
            "child automation or operation active",
        )


def scale(
    t: tuple[str, str],
    saved: dict[str, object],
    n: int,
    *,
    apply: bool,
) -> None:
    """Reconcile one deployment replica count with a verified CAS patch."""
    for attempt in range(CAS_ATTEMPTS):
        fences()
        o = get(t)
        require(saved == record(t, o), "Deployment identity or template drift")
        old = view(o["spec"])["replicas"]
        m = view(o["metadata"])
        if old == n:
            return
        patch: list[dict[str, object]] = [
            {"op": "test", "path": "/metadata/uid", "value": m["uid"]},
            {
                "op": "test",
                "path": "/metadata/resourceVersion",
                "value": m["resourceVersion"],
            },
            {"op": "test", "path": "/spec/replicas", "value": old},
            {"op": "replace", "path": "/spec/replicas", "value": n},
        ]
        cmd = [
            *K,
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
        p = subprocess.run(cmd, capture_output=True, timeout=8, check=False)
        if p.returncode == 0:
            return
        if attempt == CAS_ATTEMPTS - 1:
            msg = "CAS not accepted"
            raise RuntimeError(msg)


def rollback(baseline: dict[str, object]) -> None:
    """Withdraw the public candidate and re-admit the gated Xray deployment."""
    fences()
    for t in (DIRECT, OLD):
        require(baseline[t[1]] == record(t, get(t)), "stale rollback baseline")
    scale(DIRECT, view(baseline[DIRECT[1]]), 0, apply=True)
    end = time.monotonic() + 35
    while True:
        o = get(DIRECT)
        require(
            record(DIRECT, o) == baseline[DIRECT[1]] and view(o["spec"])["replicas"] == 0,
            "withdrawal changed",
        )
        s = view(o.get("status", {}))
        pods = entries(
            view(
                json.loads(
                    subprocess.check_output(
                        [
                            *K,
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
                )
            )["items"]
        )
        if (
            not pods
            and s.get("observedGeneration") == view(o["metadata"])["generation"]
            and s.get("replicas", 0) == 0
        ):
            break
        if time.monotonic() > end:
            msg = "withdrawal not confirmed"
            raise RuntimeError(msg)
        time.sleep(0.5)
    scale(OLD, view(baseline[OLD[1]]), 1, apply=True)
    print(
        "candidate withdrawn; gated Xray requested. "
        "Node release/permit and external payload controls separate."
    )


def main() -> None:
    """Dispatch one reviewed rollback phase against a captured baseline."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["capture", "rollback"])
    p.add_argument("file", type=Path)
    a = p.parse_args()
    if a.action == "capture":
        records: dict[str, dict[str, object]] = {}
        for t, count in ((DIRECT, 0), (OLD, 1)):
            o = get(t)
            status = view(o["status"])
            require(
                view(o["spec"])["replicas"] == count
                and status.get("readyReplicas", 0) == count
                and status["observedGeneration"] == view(o["metadata"])["generation"],
                "unexpected baseline status",
            )
            records[t[1]] = record(t, o)
        with a.file.open("x") as out:
            json.dump(records, out)
    else:
        rollback(view(json.loads(a.file.read_text())))


if __name__ == "__main__":
    main()
