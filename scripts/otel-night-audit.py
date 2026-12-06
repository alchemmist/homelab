"""Finite, read-only overnight audit alongside an already running historical job.

Does not enable production ingestion, clear prerequisites, or count as a soak.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
MAX_AUDIT_HOURS = 24


def raise_if(problem: object, message: str) -> None:
    """Abort the audit with RuntimeError when a checked condition fails."""
    if problem:
        raise RuntimeError(message)


def save(path: Path, document: object) -> None:
    """Atomically replace one audit document with its freshly staged copy."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, indent=2) + "\n")
    temporary.replace(path)


def audit(args: argparse.Namespace) -> None:
    """Run the bounded read-only audit cycles and stage each report."""
    os.umask(0o077)
    args.output.mkdir(mode=0o700, exist_ok=False)
    segregated = os.sep + "tmp" + os.sep + "otel-migration-ssh" + os.sep + "bin"
    environment = {
        **os.environ,
        "PATH": segregated + os.pathsep + os.environ["PATH"],
    }
    report = {
        "startedAt": datetime.now(UTC).isoformat(),
        "productionModified": False,
        "prerequisitesAutomaticallyCleared": False,
        "productionCutoverPerformed": False,
        "soakStarted": False,
        "cycles": [],
        "success": False,
    }
    try:
        for index in range(args.hours):
            cycle = args.output / f"cycle-{index:02d}"
            cycle.mkdir(mode=0o700)
            inventory, check = cycle / "inventory.json", cycle / "preflight.json"
            for command in ("collect", "check"):
                argv = [
                    sys.executable,
                    str(ROOT / "scripts/otel-migration-preflight.py"),
                    command,
                    "--output",
                    str(inventory if command == "collect" else check),
                ]
                if command == "check":
                    argv += ["--inventory", str(inventory)]
                with (cycle / (command + ".log")).open("x") as log:
                    result = subprocess.run(
                        argv,
                        env=environment,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        timeout=300,
                        check=False,
                    )
                raise_if(
                    result.returncode not in ((0,) if command == "collect" else (0, 1)),
                    "Read-only nightly inventory/preflight command failed",
                )
            state = json.loads(args.state.read_text())
            record = {
                "observedAt": datetime.now(UTC).isoformat(),
                "verifiedOlderBackupBlocks": sum(
                    item.get("status") == "roundtrip-verified" for item in state["blocks"].values()
                ),
                "olderBackupComplete": state.get("complete") is True,
                "sourceOperation": state.get("currentOperation"),
                "preflight": json.loads(check.read_text()),
            }
            if args.job_result.exists():
                record["historyJob"] = json.loads(args.job_result.read_text())
                raise_if(
                    record["historyJob"].get("success") is not True,
                    "Historical job failed; do not start replacement work",
                )
            cast("list[dict[str, object]]", report["cycles"]).append(record)
            save(args.output / "progress.json", report)
            if args.normalization_result.exists():
                normalized = json.loads(args.normalization_result.read_text())
                report["normalizationCompletedSuccessfully"] = normalized.get("success") is True
                raise_if(
                    normalized.get("success") is not True,
                    "Native metadata normalization failed",
                )
                if state.get("complete") is True:
                    report["success"] = True
                    report["stopReason"] = (
                        "older-backup-roundtrip-and-metadata-completed; "
                        "production prerequisites remain independent"
                    )
                    break
            if index + 1 < args.hours:
                time.sleep(3600)
        else:
            report["success"] = True
            report["stopReason"] = "finite-audit-window-ended; this-is-not-migration-completion"
    except Exception as error:
        report["errorType"] = type(error).__name__
        raise
    finally:
        report["finishedAt"] = datetime.now(UTC).isoformat()
        report["migrationCompleted"] = False
        save(args.output / "result.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("state", "job-result", "normalization-result", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--hours", type=int, default=16)
    args = parser.parse_args()
    if not 1 <= args.hours <= MAX_AUDIT_HOURS:
        parser.error(f"Audit must be finite: 1-{MAX_AUDIT_HOURS} hours")
    audit(args)
