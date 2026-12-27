"""Probe the system journal via journalctl and emit a bounded, redacted summary."""

import json
import os
import subprocess
from datetime import UTC, datetime

MAX_RECORDS = 100000
MAX_BYTES = 16 * 1024 * 1024


def invalid_record(reason: str) -> TypeError:
    """Describe one malformed journal record for the invalid-count tally."""
    return TypeError(reason)


def collect() -> dict[str, object]:
    """Read the recent system journal and summarize it without persisting bodies."""
    process = subprocess.Popen(
        [
            "journalctl",
            "--system",
            "--since=-10min",
            "--output=json",
            "--no-pager",
            "--quiet",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    records = serialized_bytes = message_bytes = invalid_records = 0
    truncated = False
    stdout = process.stdout
    if stdout is None:
        error_message = "journalctl did not expose a stdout pipe"
        raise RuntimeError(error_message)
    try:
        while line := stdout.readline(MAX_BYTES - serialized_bytes + 1):
            serialized_bytes += len(line)
            if serialized_bytes > MAX_BYTES:
                truncated = True
                process.terminate()
                break
            try:
                event = json.loads(line)
                if not isinstance(event, dict):
                    error_message = "Journal record is not an object"
                    raise invalid_record(error_message)
                message = event.get("MESSAGE", "")
                if isinstance(message, str):
                    message_bytes += len(message.encode())
                else:
                    message_bytes += len(json.dumps(message).encode())
            except (ValueError, TypeError):
                invalid_records += 1
            records += 1
            if records >= MAX_RECORDS:
                truncated = True
                process.terminate()
                break
    finally:
        stdout.close()
        try:
            return_code = process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            return_code = -1
    return {
        "schemaVersion": 1,
        "collectedAt": datetime.now(UTC).isoformat(),
        "windowSeconds": 600,
        "rootAccessVerified": os.geteuid() == 0,
        "systemJournalReadSucceeded": return_code == 0 and not truncated,
        "records": records,
        "serializedBytes": serialized_bytes,
        "messageBytes": message_bytes,
        "invalidRecords": invalid_records,
        "truncated": truncated,
        "rawLogBodiesPersisted": False,
        "productionModified": False,
    }


if __name__ == "__main__":
    print(json.dumps(collect()))
