#!/usr/bin/env python3
"""Audit/create the owned local-only admission boundary; never overwrite drift."""

import argparse
import datetime
import json
import os
import subprocess
import time
from pathlib import Path
from typing import TypedDict, cast

NAME = "homelab-socrat5-local-storage"
KINDS = ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")


class ManifestDoc(TypedDict):
    """Minimal typed view of one parsed admission-policy manifest object."""

    kind: str
    metadata: dict[str, object]
    spec: object


def require_expected_scope(docs: list[ManifestDoc]) -> None:
    """Refuse manifests outside the two owned admission-policy objects."""
    if [o["kind"] for o in docs] != list(KINDS) or any(o["metadata"]["name"] != NAME for o in docs):
        msg = "Unexpected scope"
        raise ValueError(msg)


def apply_missing(
    missing: list[ManifestDoc], before: list[object], docs: list[ManifestDoc]
) -> None:
    """Create absent objects once under a private recovery receipt directory.

    Native create is the absent-object CAS; a foreign live policy
    is never applied or replaced.
    """
    os.umask(0o077)
    receipt = Path("/var/lib/homelab-recovery") / (
        "socrat5-storage-guard-" + datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%f")
    )
    receipt.mkdir(mode=0o700)
    with (receipt / "before-and-desired.json").open("x") as f:
        json.dump({"before": before, "desired": docs}, f)
        f.flush()
        os.fsync(f.fileno())
    for o in missing:
        actual = kub(["create", "-f", "-", "-o", "json"], o)
        (receipt / (o["kind"] + ".accepted.json")).write_text(json.dumps(actual))
        if o["kind"] == KINDS[0]:
            current: dict[str, object] | None = None
            for _ in range(15):
                current = kub(["get", KINDS[0], NAME, "-o", "json"])
                if current is not None and "typeChecking" in cast(
                    "dict[str, object]", current.get("status", {})
                ):
                    break
                time.sleep(1)
            checked = cast("dict[str, object]", current)
            status = cast("dict[str, object]", checked.get("status", {}))
            if "typeChecking" not in status:
                msg = "CEL type checking not complete; binding not created"
                raise ValueError(msg)
            type_checking = cast("dict[str, object]", status.get("typeChecking", {}))
            if type_checking.get("expressionWarnings"):
                msg = "CEL type warnings; binding not created"
                raise ValueError(msg)


def kub(args: list[str], document: ManifestDoc | None = None) -> dict[str, object] | None:
    """Run one reviewed kubectl read/create operation and return its parsed object."""
    p = subprocess.run(
        [
            "env",
            "K3S_CONFIG_FILE=/dev/null",
            "kubectl",
            "--kubeconfig",
            "/etc/rancher/k3s/k3s.yaml",
            *args,
        ],
        input=None if document is None else json.dumps(document),
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if p.returncode:
        msg = "Kubernetes operation failed; inspect privately, do not replay writes"
        raise RuntimeError(msg)
    return json.loads(p.stdout) if p.stdout.strip() else None


def canonical(spec: object) -> object:
    """Return the server-comparable form of one admission-policy spec."""
    s = json.loads(json.dumps(spec))
    c = s.get("matchConstraints")
    if c:
        if c.get("matchPolicy") == "Equivalent":
            c.pop("matchPolicy")
        for name in ("namespaceSelector", "objectSelector"):
            if c.get(name) == {}:
                c.pop(name)
        for r in c.get("resourceRules", []):
            if r.get("scope") == "*":
                r.pop("scope")
    return s


def validate_existing(want: ManifestDoc, have: ManifestDoc) -> None:
    """Refuse adopting a foreign object or reconciling guard drift by overwrite."""
    labels = cast("dict[str, object]", have["metadata"].get("labels", {}))
    if labels.get("homelab.io/owner") != "socrat5-worker":
        msg = "Foreign ownership; refuse adoption"
        raise ValueError(msg)
    if canonical(want["spec"]) != canonical(have["spec"]):
        msg = "Admission guard drift; explicit review/preimage/CAS required"
        raise ValueError(msg)


def main() -> None:
    """Audit or create the owned admission objects from their reviewed manifest."""
    p = argparse.ArgumentParser(__doc__)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    docs = json.loads(args.manifest.read_text())
    require_expected_scope(docs)
    before: list[object] = [
        kub(["get", o["kind"], NAME, "--ignore-not-found", "-o", "json"]) for o in docs
    ]
    for want, have in zip(docs, before, strict=False):
        if have:
            validate_existing(want, cast("ManifestDoc", have))
    missing = [o for o, have in zip(docs, before, strict=False) if not have]
    if before[1] and not before[0]:
        msg = "Partial live binding: inspect first"
        raise ValueError(msg)
    if args.apply and missing:
        apply_missing(missing, before, docs)
    print(
        json.dumps(
            {
                "operations": len(missing),
                "apply": args.apply,
                "policy": NAME,
                "live_overwrites": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
