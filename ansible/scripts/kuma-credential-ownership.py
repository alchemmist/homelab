#!/usr/bin/env python3
"""Preserve existing Kuma DB credentials; detach only an obsolete GitOps tracking tag."""

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
from pathlib import Path

NS = "uptime-kuma"
NAME = "uptime-kuma-db"
TRACK = "uptime-kuma:/Secret:uptime-kuma/uptime-kuma-db"

type _JSON = dict[str, object]


def require(ok: object, message: str) -> None:
    """Raise an error when a required condition is not met."""
    if not ok:
        raise RuntimeError(message)


def child(doc: _JSON, key: str) -> _JSON:
    """Return one nested JSON object, refusing a value of another shape."""
    value = doc[key]
    if not isinstance(value, dict):
        msg = f"{key} is not a JSON object"
        raise TypeError(msg)
    return {str(k): v for k, v in value.items()}


def rows(doc: _JSON, key: str) -> list[_JSON]:
    """Return one JSON array of objects, refusing a value of another shape."""
    value = doc[key]
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        msg = f"{key} is not a JSON array of objects"
        raise TypeError(msg)
    return [{str(k): v for k, v in row.items()} for row in value if isinstance(row, dict)]


def get(kind: str, name: str, ns: str = NS) -> _JSON:
    """Read one Kubernetes object from the API as JSON."""
    document: _JSON = json.loads(
        subprocess.check_output(["kubectl", "-n", ns, "get", kind, name, "-o", "json"])
    )
    return document


def main() -> None:
    """Run the command-line entry point."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    a = p.parse_args()
    os.umask(0o077)
    root = Path("/var/lib/homelab-kuma-credential-ownership")
    require(not root.is_symlink(), "Unsafe state path")
    root.mkdir(mode=0o700, exist_ok=True)
    require(
        root.stat().st_uid == 0 and not root.stat().st_mode & 0o077,
        "Unsafe state ownership",
    )
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(not (root / "uncertain.json").exists(), "Uncertain prior write")
        before = get("secret", NAME)
        meta = child(before, "metadata")
        ann = child(meta, "annotations")
        require(
            ann.get("meta.helm.sh/release-name") == "uptime-kuma"
            and ann.get("meta.helm.sh/release-namespace") == NS,
            "Foreign secret",
        )
        data = child(before, "data")
        require(
            set(data) == {"password", "root-password"} and all(data.values()),
            "Incomplete existing credentials",
        )
        if (
            "argocd.argoproj.io/tracking-id" not in ann
            and ann.get("helm.sh/resource-policy") == "keep"
        ):
            print(json.dumps({"operations": 0, "applied": False}))
            return
        require(ann.get("argocd.argoproj.io/tracking-id") == TRACK, "Foreign tracking owner")
        app = get("applications.argoproj.io", "uptime-kuma", "argocd")
        require(
            child(child(child(app, "spec"), "syncPolicy"), "automated")["prune"] is False,
            "Never prune credentials",
        )
        status = child(app, "status")
        resource = next(
            r for r in rows(status, "resources") if r["kind"] == "Secret" and r["name"] == NAME
        )
        require(
            resource.get("requiresPruning") is True,
            "Desired manifests still manage the credential: stop",
        )
        context = {
            "uid": meta["uid"],
            "resourceVersion": meta["resourceVersion"],
            "source_revision": child(status, "sync")["revision"],
            "credential_hash": hashlib.sha256(
                json.dumps(data, sort_keys=True).encode()
            ).hexdigest(),
        }
        digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
        if a.apply:
            require(a.approve_plan_hash == digest, "Fresh plan hash required")
            (root / "before.json").write_text(json.dumps(before))
            (root / "uncertain.json").write_text(json.dumps(context))
            patch = [
                {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
                {
                    "op": "test",
                    "path": "/metadata/resourceVersion",
                    "value": meta["resourceVersion"],
                },
                {
                    "op": "remove",
                    "path": "/metadata/annotations/argocd.argoproj.io~1tracking-id",
                },
                {
                    "op": "add",
                    "path": "/metadata/annotations/helm.sh~1resource-policy",
                    "value": "keep",
                },
            ]
            subprocess.run(
                [
                    "kubectl",
                    "-n",
                    NS,
                    "patch",
                    "secret",
                    NAME,
                    "--type=json",
                    "--patch-file=/dev/stdin",
                ],
                input=json.dumps(patch),
                text=True,
                check=True,
                capture_output=True,
            )
            after = get("secret", NAME)
            require(
                child(after, "metadata")["uid"] == meta["uid"]
                and child(after, "data") == data,
                "Credential data changed; stop",
            )
            after_ann = child(child(after, "metadata"), "annotations")
            require(
                after_ann.get("argocd.argoproj.io/tracking-id") is None
                and after_ann.get("helm.sh/resource-policy") == "keep",
                "Ownership update not confirmed",
            )
            (root / "after.json").write_text(json.dumps(after))
            (root / "uncertain.json").unlink()
        print(
            json.dumps(
                {
                    "operations": 1,
                    "plan_hash": digest,
                    "applied": a.apply,
                    "credential_data_replacement": False,
                }
            )
        )


if __name__ == "__main__":
    main()
