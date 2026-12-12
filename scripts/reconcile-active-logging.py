#!/usr/bin/env python3
"""Reconcile metadata receipts with running regular containers / running host units.

Consumes metadata-only snapshots; never reads application logs.
"""

import argparse
import collections
import importlib.machinery
import importlib.util
import json
import pathlib
from typing import cast

WINDOW_TOLERANCE_SECONDS = 0.001

p = argparse.ArgumentParser()
p.add_argument("--pods", required=True)
p.add_argument("--metadata", required=True)
p.add_argument("--host-prefix", required=True)
p.add_argument("--output", required=True)
p.add_argument(
    "--source-counts",
    help="Metadata-only aligned stdout counts; bodies must not be persisted",
)
a = p.parse_args()
spec = cast(
    "importlib.machinery.ModuleSpec",
    importlib.util.spec_from_file_location(
        "coverage", pathlib.Path(__file__).with_name("logging-coverage.py")
    ),
)
c = importlib.util.module_from_spec(spec)
cast("importlib.abc.Loader", spec.loader).exec_module(c)
pods = json.loads(pathlib.Path(a.pods).read_text())
metadata = json.loads(pathlib.Path(a.metadata).read_text())
if metadata.get("failedQueries"):
    msg = "STOP: incomplete metadata queries"
    raise SystemExit(msg)
source_counts = {}
if a.source_counts:
    snapshot = json.loads(pathlib.Path(a.source_counts).read_text())
    if (
        not metadata.get("evaluationTimeFixed")
        or abs(snapshot["end"] - metadata["observedAtUnix"]) > WINDOW_TOLERANCE_SECONDS
        or abs(snapshot["end"] - snapshot["start"] - 600) > WINDOW_TOLERANCE_SECONDS
    ):
        msg = "STOP: source/query windows not aligned"
        raise SystemExit(msg)
    source_counts = {(r["namespace"], r["pod"], r["container"]): r for r in snapshot["sources"]}
sources = []
excluded: collections.Counter[str] = collections.Counter()
for pod in pods["items"]:
    running = {
        s["name"]
        for s in pod.get("status", {}).get("containerStatuses", [])
        if "running" in s.get("state", {})
    }
    job = any(o["kind"] == "Job" for o in pod["metadata"].get("ownerReferences", []))
    for container in pod["spec"]["containers"]:
        if (
            job
            or pod.get("status", {}).get("phase") != "Running"
            or container["name"] not in running
        ):
            excluded["job_or_nonrunning_regular"] += 1
            continue
        sources.append(
            {
                "kind": "container",
                "namespace": pod["metadata"]["namespace"],
                "pod": pod["metadata"]["name"],
                "container": container["name"],
                "node": pod["spec"].get("nodeName", ""),
                "emission": "unknown",
            }
        )
    excluded["init_or_ephemeral"] += len(pod["spec"].get("initContainers", [])) + len(
        pod["spec"].get("ephemeralContainers", [])
    )
for n in range(4):
    text = pathlib.Path(a.host_prefix + str(n) + ".txt").read_text()
    journal = json.loads(text.split("JOURNAL_COUNTS ", 1)[1])
    for line in text.split("JOURNAL_COUNTS", 1)[0].splitlines():
        unit = line.split()[0]
        if unit.endswith(".service"):
            sources.append(
                {
                    "kind": "host",
                    "host": f"socrat-{n}",
                    "unit": unit,
                    "emission": "unknown",
                    "journalVisibleCount600": journal.get(unit, 0),
                    "journalVisibility": "unprivileged-not-complete",
                }
            )
rows = c.assess(sources, metadata["600"], metadata["3600"])
for r in rows:
    r["count600"] = sum(
        v["count"]
        for v in {
            json.dumps(p["labels"], sort_keys=True): p
            for p in metadata["600"]
            if c.matches(r, p["labels"])
        }.values()
    )
    r["count3600"] = sum(
        v["count"]
        for v in {
            json.dumps(p["labels"], sort_keys=True): p
            for p in metadata["3600"]
            if c.matches(r, p["labels"])
        }.values()
    )
    r["cause"] = (
        "canonical-receipt"
        if r["canonical"]
        else "legacy-labels"
        if r["fresh"]
        else "hour-receipt-not-fresh"
        if r["deliveredInHour"]
        else "no-receipt-emission-unproven"
    )
    r["normalization"] = (
        "canonical"
        if r["canonical"]
        else "legacy-observed"
        if r["legacyObserved"]
        else "unobserved"
    )
    if r["kind"] == "container":
        source = source_counts.get((r["namespace"], r["pod"], r["container"]))
        if source:
            r["stdoutCount600"] = source.get("count")
            r["sourceCountStatus"] = source["status"]
            if source["status"] == "ok" and not r["fresh"]:
                r["cause"] = (
                    "stdout-emission-without-receipt-investigate"
                    if source["count"]
                    else "no-heartbeat-exclusion-no-stdout-in-window"
                )
        if (
            r["namespace"] == "cattle-monitoring-system"
            and r["pod"].startswith("prometheus-kube-prometheus-stack-prometheus-")
            and r["container"] == "otel-cluster"
            and not r["fresh"]
        ):
            r["cause"] = "agent-self-logs-explicitly-excluded"
    if r["kind"] == "host" and r["journalVisibleCount600"] > 0 and not r["fresh"]:
        r["cause"] = "journal-emission-without-fresh-matched-receipt-investigate-labels-checkpoint"
result = {
    "observedAtUnix": metadata["observedAtUnix"],
    "lokiLogBodiesFetched": False,
    "logBodiesPersistedOrOutput": False,
    "sourceEvidence": (
        "aligned stdout counts (transient process memory only), unprivileged journal metadata"
    )
    if a.source_counts
    else "journal metadata only",
    "evaluationTimeFixed": metadata.get("evaluationTimeFixed", False),
    "denominator": "running regular non-Job containers plus running system services",
    "excluded": dict(excluded),
    "summary": dict(collections.Counter(r["cause"] for r in rows)),
    "sources": rows,
}
out = pathlib.Path(a.output)
out.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
keys = [
    "kind",
    "host",
    "unit",
    "namespace",
    "pod",
    "container",
    "node",
    "count600",
    "count3600",
    "canonical",
    "normalization",
    "stdoutCount600",
    "sourceCountStatus",
    "journalVisibleCount600",
    "cause",
]
out.with_suffix(".tsv").write_text(
    "\t".join(keys)
    + "\n"
    + "".join("\t".join(str(r.get(k, "")) for k in keys) + "\n" for r in rows)
)
print(json.dumps(result["summary"]))
