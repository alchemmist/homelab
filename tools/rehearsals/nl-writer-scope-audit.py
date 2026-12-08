#!/usr/bin/env python3
"""Read-only mount scope inventory. Never persist or print whole workload specifications."""

import collections
import json
from pathlib import PurePosixPath
import subprocess

DB = PurePosixPath("/srv/x-ui-lab/db")


def paths(spec):
    volumes = {}
    for vol in spec.get("volumes", []):
        if "hostPath" not in vol:
            continue
        raw = vol["hostPath"]["path"]
        path = PurePosixPath(raw)
        if (
            path == DB
            or path in DB.parents
            or DB in path.parents
            or raw.endswith("/")
            or "//" in raw
            or any(x in (".", "..") for x in raw.split("/"))
        ):
            volumes[vol["name"]] = raw
    writable = set()
    readonly = set()
    for key in ("containers", "initContainers", "ephemeralContainers"):
        for c in spec.get(key, []):
            for m in c.get("volumeMounts", []):
                if m["name"] in volumes:
                    (readonly if m.get("readOnly", False) else writable).add(
                        volumes[m["name"]]
                    )
    return writable, readonly


def audit(resources):
    counts = collections.Counter()
    sites = collections.Counter()
    writes = []
    for obj in resources:
        kind = obj["kind"]
        spec = obj["spec"]
        meta = obj["metadata"]
        if kind == "CronJob":
            spec = spec["jobTemplate"]["spec"]
        if kind != "Pod":
            spec = spec["template"]["spec"]
        w, r = paths(spec)
        counts[kind] += 1
        site = (
            spec.get("nodeName")
            or spec.get("nodeSelector", {}).get("kubernetes.io/hostname")
            or "(not pinned by name)"
        )
        if kind == "Pod":
            sites[site] += 1
        if w:
            writes.append((kind, meta["namespace"], meta["name"], site, sorted(w)))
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
