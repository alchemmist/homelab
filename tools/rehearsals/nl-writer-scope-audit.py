#!/usr/bin/env python3
"""Read-only mount scope inventory. Never persist or print whole workload specifications."""

import collections
import json
import subprocess
from pathlib import PurePosixPath
from typing import cast

DB = PurePosixPath("/srv/x-ui-lab/db")


def paths(spec: "dict[str, object]") -> "tuple[set[str], set[str]]":
    """Collect the writable and read-only DB host path mounts of one pod spec."""
    volumes: dict[str, str] = {}
    for vol in cast("list[dict[str, object]]", spec.get("volumes", [])):
        if "hostPath" not in vol:
            continue
        raw = cast("str", cast("dict[str, object]", vol["hostPath"])["path"])
        path = PurePosixPath(raw)
        volume = cast("str", vol["name"])
        if (
            path == DB
            or path in DB.parents
            or DB in path.parents
            or raw.endswith("/")
            or "//" in raw
            or any(x in (".", "..") for x in raw.split("/"))
        ):
            volumes[volume] = raw
    writable: set[str] = set()
    readonly: set[str] = set()
    for key in ("containers", "initContainers", "ephemeralContainers"):
        for c in cast("list[dict[str, object]]", spec.get(key, [])):
            for m in cast("list[dict[str, object]]", c.get("volumeMounts", [])):
                mount = cast("str", m["name"])
                if mount in volumes:
                    (readonly if m.get("readOnly", False) else writable).add(volumes[mount])
    return writable, readonly


def audit(resources: "list[dict[str, object]]") -> "dict[str, object]":
    """Fold every workload spec into one mount-scope report."""
    counts: collections.Counter[str] = collections.Counter()
    sites: collections.Counter[str] = collections.Counter()
    writes: list[tuple[str, str, str, str, list[str]]] = []
    for obj in resources:
        kind = cast("str", obj["kind"])
        spec = cast("dict[str, object]", obj["spec"])
        meta = cast("dict[str, object]", obj["metadata"])
        if kind == "CronJob":
            spec = cast("dict[str, object]", cast("dict[str, object]", spec["jobTemplate"])["spec"])
        if kind != "Pod":
            spec = cast("dict[str, object]", cast("dict[str, object]", spec["template"])["spec"])
        w, r = paths(spec)
        counts[kind] += 1
        site = cast(
            "str",
            spec.get("nodeName")
            or cast("dict[str, object]", spec.get("nodeSelector", {})).get("kubernetes.io/hostname")
            or "(not pinned by name)",
        )
        if kind == "Pod":
            sites[site] += 1
        if w:
            writes.append(
                (
                    kind,
                    cast("str", meta["namespace"]),
                    cast("str", meta["name"]),
                    site,
                    sorted(w),
                )
            )
        elif r:
            counts["readonly-only"] += 1
    return {
        "counts": dict(sorted(counts.items())),
        "pod_nodes": dict(sorted(sites.items())),
        "writable_candidates": sorted(writes),
    }


if __name__ == "__main__":
    result = []
    for kind in (
        "pods",
        "deployments.apps",
        "daemonsets.apps",
        "statefulsets.apps",
        "replicasets.apps",
        "jobs.batch",
        "cronjobs.batch",
        "replicationcontrollers",
    ):
        data = subprocess.check_output(
            [
                "kubectl",
                "--context=Socrat",
                "--request-timeout=20s",
                "get",
                kind,
                "-A",
                "-o",
                "json",
            ],
            timeout=60,
        )
        result.extend(json.loads(data)["items"])
    print(json.dumps(audit(result), indent=2))
