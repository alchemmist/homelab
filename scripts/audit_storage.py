#!/usr/bin/env python3
"""Read-only PV/mount inventory. Never creates pods, reads datasets or uses sudo."""

import argparse
import datetime
import json
import subprocess
from collections.abc import Mapping
from subprocess import CompletedProcess
from typing import cast

NODE_CHOICE_COUNT = 6


def _mapping(value: object) -> "dict[str, object]":
    """Return the narrowed mapping view of one Kubernetes object value."""
    if not isinstance(value, Mapping):
        return {}
    return cast("dict[str, object]", value)


def _sequence(value: object) -> "tuple[object, ...]":
    """Return the narrowed tuple view of one Kubernetes object value."""
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(value)


def run(*args: str, stdin_text: "str | None" = None) -> "CompletedProcess[str]":
    """Run one read-only capture subprocess with a bounded timeout."""
    return subprocess.run(
        list(args), text=True, capture_output=True, timeout=120, check=False, input=stdin_text
    )


def kub(resource: str) -> "list[object]":
    """Return every object of the given kind across all namespaces."""
    result = run("kubectl", "--context", "Socrat", "get", resource, "-A", "-o", "json")
    result.check_returncode()
    payload = json.loads(result.stdout)
    return list(payload["items"])


def _binding_matches(pv: Mapping[str, object], pvc: Mapping[str, object]) -> bool:
    """Require both binding directions and a live, unambiguous claim identity."""
    meta = _mapping(pv.get("metadata"))
    owner = _mapping(pvc.get("metadata"))
    ref = _mapping(_mapping(pv.get("spec")).get("claimRef"))
    return (
        bool(meta.get("uid"))
        and bool(meta.get("name"))
        and not meta.get("deletionTimestamp")
        and not owner.get("deletionTimestamp")
        and _mapping(pv.get("status")).get("phase") == "Bound"
        and _mapping(pvc.get("status")).get("phase") == "Bound"
        and _mapping(pvc.get("spec")).get("volumeName") == meta.get("name")
        and all(ref.get(k) and ref[k] == owner.get(k) for k in ("namespace", "name", "uid"))
    )


def _references(pods: list[object], claim: Mapping[str, object]) -> list[dict[str, object]]:
    """Return nonterminal Pod references, not proof of mounted or writable data."""
    result = []
    for document in pods:
        pod = _mapping(document)
        meta = _mapping(pod.get("metadata"))
        if meta.get("namespace") != claim.get("namespace"):
            continue
        if _mapping(pod.get("status")).get("phase") in {"Failed", "Succeeded"}:
            continue
        spec = _mapping(pod.get("spec"))
        if any(
            _mapping(_mapping(volume).get("persistentVolumeClaim")).get("claimName")
            == claim["name"]
            for volume in _sequence(spec.get("volumes"))
        ):
            result.append({"pod": meta["name"], "node": spec.get("nodeName")})
    return result


def inventory(pvs: list[object], pods: list[object], pvcs: list[object]) -> list[dict[str, object]]:
    """Keep unmatched PVs visible without attributing another claim's consumers."""
    rows: list[dict[str, object]] = []
    for document in pvs:
        if not isinstance(document, dict):
            continue
        pv = document
        spec = _mapping(pv["spec"])
        claim = _mapping(spec.get("claimRef", {}))
        verified = any(_binding_matches(pv, _mapping(pvc)) for pvc in pvcs)
        consumers = _references(pods, claim) if verified else []
        affinity = _mapping(spec.get("nodeAffinity", {}))
        required = _mapping(affinity.get("required", {}))
        terms = _sequence(required.get("nodeSelectorTerms", []))
        nodes = sorted(
            {
                str(value)
                for term in terms
                if isinstance(term, Mapping)
                for expression in _sequence(_mapping(term).get("matchExpressions", []))
                if (
                    isinstance(expression, Mapping)
                    and _mapping(expression)["key"] == "kubernetes.io/hostname"
                    and _mapping(expression)["operator"] == "In"
                )
                for value in _sequence(_mapping(expression).get("values", []))
            }
        )
        backend = _mapping(spec.get("local") or spec.get("hostPath") or spec.get("nfs") or {})
        rows.append(
            {
                "pv": _mapping(pv["metadata"])["name"],
                "pv_uid": _mapping(pv["metadata"]).get("uid"),
                "binding_verified": verified,
                "claim": claim,
                "phase": _mapping(pv.get("status", {})).get("phase"),
                "class": spec.get("storageClassName", ""),
                "requested_capacity": spec["capacity"],
                "reclaim": spec["persistentVolumeReclaimPolicy"],
                "nodes": nodes,
                "backend": backend,
                "consumers": consumers,
            }
        )
    return rows


def main() -> None:
    """Print the read-only PV/claim/consumer and mount inventory for one node.

    The remote program is fixed; paths travel as JSON on stdin,
    never interpolated into shell.
    """
    parser = argparse.ArgumentParser(__doc__)
    node_choices = [f"socrat-{i}" for i in range(NODE_CHOICE_COUNT)]
    parser.add_argument("--node", default="socrat-5", choices=node_choices)
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="Skip SSH and filesystem inspection for all PVs",
    )
    args = parser.parse_args()
    rows = inventory(kub("pv"), kub("pods"), kub("pvc"))
    if args.metadata_only:
        for row in rows:
            del row["backend"]
        print(
            json.dumps(
                {"observed_at": datetime.datetime.now(datetime.UTC).isoformat(), "pvs": rows},
                indent=2,
            )
        )
        return
    paths = sorted(
        {
            str(backend["path"])
            for r in rows
            if isinstance(r["backend"], Mapping)
            and (backend := _mapping(r["backend"]))
            and "path" in backend
            and isinstance(r["nodes"], (list, set, tuple))
            and args.node in r["nodes"]
        }
    )
    system_paths = [
        "/",
        "/mnt/files",
        "/var/lib/rancher/k3s",
        "/var/lib/containerd",
        "/var/log",
        "/home",
    ]
    remote = """import json,sys,subprocess,os
paths=json.load(sys.stdin)
cols=['TARGET','SOURCE','FSTYPE']
mounts=subprocess.run(['findmnt','-rn','-o',','.join(cols)],text=True,capture_output=True,check=True)
cols=['target','source','fstype']
mounts=[dict(zip(cols,line.split())) for line in mounts.stdout.splitlines() if len(line.split())==3]
out=[]
for path in paths:
 opts=['-J','-T',path,'-o','TARGET,SOURCE,FSTYPE,OPTIONS']
 r=subprocess.run(['findmnt',*opts],text=True,capture_output=True)
 d=subprocess.run(['du','-sx','--block-size=1',path],text=True,capture_output=True,timeout=60)
 pref=lambda m:path==m['target'] or path.startswith(m['target'].rstrip('/')+'/')
 candidates=[m for m in mounts if pref(m)]
 inferred=max(candidates,key=lambda m:len(m['target'])) if candidates else None
 note='mount-table longest-prefix; not canonical path proof when stat is denied'
 item={'mount_table_resolution':inferred,'resolution_note':note,'path':path,
  'mount':json.loads(r.stdout) if r.returncode==0 else None,
  'mount_complete':r.returncode==0,'du_complete':d.returncode==0,
  'used_bytes':int(d.stdout.split()[0]) if d.returncode==0 else None}
 try:
  v=os.statvfs(path)
  item['filesystem']={'capacity_bytes':v.f_blocks*v.f_frsize,
   'available_bytes':v.f_bavail*v.f_frsize,'inodes':v.f_files,'inodes_free':v.f_favail}
 except OSError as e:item['stat_error']=str(e)
 out.append(item)
print(json.dumps(out))"""
    result = run(
        "ssh",
        "-o",
        "BatchMode=yes",
        args.node,
        "python3 -c " + __import__("shlex").quote(remote),
        stdin_text=json.dumps(sorted({*paths, *system_paths})),
    )
    result.check_returncode()
    print(
        json.dumps(
            {
                "observed_at": datetime.datetime.now(datetime.UTC).isoformat(),
                "node": args.node,
                "pvs": rows,
                "mount_inspection": json.loads(result.stdout),
                "storage_classes": kub("storageclasses"),
                "limitations": [
                    "du failures are unknown, never zero",
                    "PVC capacity is not a directory quota",
                    "No dataset contents read; root-only disk usage requires operator measurement",
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
