"""Repair only the raw Store's query gap; never changes samples or retention.

Preserves the full original Deployment privately, removes only the known -12h
read clamp and verifies native raw queries with/without query deduplication.
"""

import argparse
import importlib.util
import json
import os
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "store_boundary_bootstrap", ROOT / "scripts/otel-production-bootstrap.py"
)
EXPECTED_SERIES_COUNT = 78
if SPEC is None or SPEC.loader is None:
    message = "Store boundary cannot resolve the production bootstrap module"
    raise RuntimeError(message)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)
NS = "cattle-monitoring-system"


def unclamped(arguments: "list[str]") -> "list[str]":
    """Drop the known -12h read clamp from the raw Store container arguments."""
    limits = [value for value in arguments if value.startswith("--max-time")]
    if limits not in [[], ["--max-time=-12h"]]:
        msg = "Unexpected raw Store limit; manual review required"
        raise ValueError(msg)
    return [value for value in arguments if value != "--max-time=-12h"]


def query(stamp: str, *, dedup: bool) -> "list[dict[str, object]]":
    """Run one native raw Store query and return its series rows."""
    params = urllib.parse.urlencode(
        {
            "query": "count(up)",
            "time": stamp,
            "max_source_resolution": "0s",
            "partial_response": "false",
            "dedup": str(dedup).lower(),
        }
    )
    result = BOOTSTRAP.kube(
        "get",
        "--raw",
        "/api/v1/namespaces/"
        + NS
        + "/services/http:thanos-query:9090/proxy/api/v1/query?"
        + params,
    )
    if result.get("status") != "success" or result.get("warnings"):
        msg = "Native query failed or was partial"
        raise ValueError(msg)
    data = cast("dict[str, object]", result["data"])
    return cast("list[dict[str, object]]", data["result"])


def await_rollout(deadline: float) -> None:
    """Block until the patched Store deployment reports exactly one ready replica."""
    while True:
        current: dict[str, object] | None = cast(
            "dict[str, object] | None",
            BOOTSTRAP.kube("-n", NS, "get", "deployment", "thanos-store", "-o", "json"),
        )
        if current is None:
            message = "Deployment probe did not return a document in time"
            raise RuntimeError(message)
        state = cast("dict[str, object]", current.get("status", {}))
        if (
            cast("int", state.get("observedGeneration", 0))
            >= cast("int", cast("dict[str, object]", current["metadata"])["generation"])
            and state.get("updatedReplicas") == 1
            and state.get("availableReplicas") == 1
            and state.get("replicas") == 1
            and not state.get("unavailableReplicas", 0)
        ):
            return
        if time.monotonic() >= deadline:
            msg = "Native raw Store rollout deadline exceeded"
            raise TimeoutError(msg)
        time.sleep(3)


def await_recovery(stamp: str, deadline: float) -> None:
    """Block until the native query again reports the captured series count."""
    while True:
        restored = query(stamp, dedup=True)
        if restored and (
            float(cast("str", cast("list[object]", restored[0]["value"])[1]))
            == EXPECTED_SERIES_COUNT
        ):
            return
        if time.monotonic() >= deadline:
            msg = "Native raw query did not recover captured historical interval"
            raise TimeoutError(msg)
        time.sleep(3)


def verify_series(after: "Mapping[str, Mapping[str, list[dict[str, object]]]]") -> None:
    """Assert every captured raw interval still reports exactly one expected row."""
    for result in after.values():
        for rows in result.values():
            series_value = cast("list[object]", rows[0]["value"])
            if len(rows) != 1 or float(cast("str", series_value[1])) != EXPECTED_SERIES_COUNT:
                msg = "Native historical series count changed or was doubled"
                raise ValueError(msg)


def run(output: Path) -> None:
    """Strip the Store read clamp and verify native raw queries around it."""
    os.umask(0o077)
    output.mkdir(mode=0o700)
    status: dict[str, object] = {
        "success": False,
        "samplesModified": False,
        "retentionChanged": False,
        "prometheusOrCollectorRestarted": False,
        "datasourceUidChanged": False,
    }
    try:
        before = BOOTSTRAP.kube("-n", NS, "get", "deployment", "thanos-store", "-o", "json")
        (output / "deployment-before-private.json").write_text(json.dumps(before, indent=2) + "\n")
        container = next(
            item
            for item in before["spec"]["template"]["spec"]["containers"]
            if item["name"] == "thanos"
        )
        arguments = unclamped(container["args"])
        stamps = [
            "2026-10-31T19:00:00Z",
            "2026-10-31T19:50:00Z",
            "2026-10-31T20:15:00Z",
        ]
        prior = {stamp: query(stamp, dedup=True) for stamp in stamps}
        (output / "queries-before.json").write_text(json.dumps(prior, indent=2) + "\n")
        if arguments != container["args"]:
            BOOTSTRAP.kube(
                "-n",
                NS,
                "patch",
                "deployment",
                "thanos-store",
                "--type=strategic",
                "-p",
                json.dumps(
                    {
                        "spec": {
                            "template": {
                                "spec": {"containers": [{"name": "thanos", "args": arguments}]}
                            }
                        }
                    }
                ),
                "-o",
                "json",
            )
        deadline = time.monotonic() + 240
        await_rollout(deadline)
        await_recovery(stamps[1], deadline)
        after = {
            stamp: {"dedupTrue": query(stamp, dedup=True), "dedupFalse": query(stamp, dedup=False)}
            for stamp in stamps
        }
        verify_series(after)
        status.update(
            success=True,
            removedFlag="--max-time=-12h",
            queriesBefore=prior,
            queriesAfter=after,
            completedAt=datetime.now(UTC).isoformat(),
            newContinuousSoakRequired=True,
        )
    except Exception as error:
        status["errorType"] = type(error).__name__
        raise
    finally:
        (output / "result.json").write_text(json.dumps(status, indent=2) + "\n")
    print(
        json.dumps(
            {
                key: status[key]
                for key in [
                    "success",
                    "samplesModified",
                    "retentionChanged",
                    "prometheusOrCollectorRestarted",
                    "newContinuousSoakRequired",
                ]
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output)
