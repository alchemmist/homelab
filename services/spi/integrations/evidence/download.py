#!/usr/bin/env python3
"""Download text evidence from App comments; uses gh auth and verifies SHA-256."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import cast

type _Json = Mapping[str, object]

SPI_GITHUB_APP_ID = 5569869
SPI_ACTOR_ID = 351189559
MAX_PARTS = 100


def _trusted_bot(actor: _Json, app: _Json) -> bool:
    """Confirm the comment came from the pinned socrat app or its identity."""
    if actor.get("type") != "Bot":
        return False
    if app.get("id") is not None:
        return app.get("id") == SPI_GITHUB_APP_ID
    return actor.get("id") == SPI_ACTOR_ID


def _collect_parts(
    comments: list[_Json], event_key: str
) -> "dict[tuple[str, str, str, int], dict[int, str]]":
    """Group unverified artifact parts per (artifact id, name, checksum, total)."""
    grouped: dict[tuple[str, str, str, int], dict[int, str]] = {}
    for comment in comments:
        actor = cast("_Json", comment.get("user", {}))
        app = cast("_Json", comment.get("performed_via_github_app") or {})
        if not _trusted_bot(actor, app):
            continue
        body = cast("str", comment.get("body") or "")
        if "<!-- socrat-spi-artifact:" + event_key + ":" not in body:
            continue
        header = re.match(
            r"## Evidence ([A-Z0-9]+) — ([A-Za-z0-9_.-]+) "
            r"\(part ([0-9]+)/([0-9]+)\)\n\nSHA-256: `([a-f0-9]{64})`",
            body,
        )
        block = re.search(r"\n\n(?P<fence>`{4,})text\n(?P<data>.*?)\n(?P=fence)\n", body, re.DOTALL)
        if not header or not block:
            msg = "INVALID_ARTIFACT_COMMENT"
            raise ValueError(msg)
        aid, name, part, total, checksum = header.groups()
        key = (aid, name, checksum, int(total))
        number = int(part)
        if not 1 <= number <= int(total) <= MAX_PARTS or name in (".", ".."):
            msg = "INVALID_PART"
            raise ValueError(msg)
        pieces = grouped.setdefault(key, {})
        if number in pieces and pieces[number] != block["data"]:
            msg = "CONFLICTING_ARTIFACT_PART"
            raise ValueError(msg)
        pieces[number] = block["data"]
    return grouped


def reconstruct(comments: list[_Json], event_key: str) -> dict[str, bytes]:
    """Reassemble and verify one event's evidence artifacts from issue comments."""
    grouped = _collect_parts(comments, event_key)
    output: dict[str, bytes] = {}
    for (aid, name, checksum, total), pieces in grouped.items():
        if set(pieces) != set(range(1, total + 1)):
            msg = "MISSING_ARTIFACT_PART"
            raise ValueError(msg)
        data = "".join(pieces[n] for n in range(1, total + 1)).encode()
        if hashlib.sha256(data).hexdigest() != checksum:
            msg = "ARTIFACT_CHECKSUM_MISMATCH"
            raise ValueError(msg)
        output[aid + "-" + name] = data
    if not output:
        msg = "NO_EVIDENCE_FOR_EVENT"
        raise ValueError(msg)
    _verify_manifest(output, event_key)
    return output


def _verify_manifest(output: dict[str, bytes], event_key: str) -> None:
    """Fail unless the event manifest is present, matching and checksum-consistent."""
    candidates = (json.loads(value) for key, value in output.items() if key.startswith("MANIFEST-"))
    matches = [
        item for item in candidates if isinstance(item, dict) and item.get("event_key") == event_key
    ]
    if len(matches) != 1:
        msg = "MISSING_OR_WRONG_MANIFEST"
        raise ValueError(msg)
    manifest_rows = cast("list[dict[str, object]]", matches[0]["artifacts"])
    for artifact in manifest_rows:
        artifact_key = cast("str", artifact["id"]) + "-" + cast("str", artifact["name"])
        data = output.get(artifact_key)
        if data is None:
            if artifact["stored_chars"]:
                msg = "MISSING_MANIFEST_ARTIFACT"
                raise ValueError(msg)
            continue
        if hashlib.sha256(data).hexdigest() != artifact["sha256"]:
            msg = "MANIFEST_CHECKSUM_MISMATCH"
            raise ValueError(msg)


def main() -> int:
    """Fetch one event's comments and write verified evidence to disk."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--event", required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.issue <= 0 or not re.fullmatch("[a-f0-9]{64}", args.event):
        p.error("positive issue and 64-character event key required")
    pages = json.loads(
        subprocess.check_output(
            [
                "gh",
                "api",
                "repos/alchemmist/homelab/issues/" + str(args.issue) + "/comments",
                "--paginate",
                "--slurp",
            ]
        )
    )
    files = reconstruct([c for page in pages for c in page], args.event)
    os.umask(0o077)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, data in files.items():
        path = args.output / name
        if path.exists():
            if path.is_symlink() or path.read_bytes() != data:
                msg = "EXISTING_OUTPUT_DIFFERS"
                raise ValueError(msg)
            continue
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
    sys.stdout.write("Verified and saved " + str(len(files)) + " evidence artifacts.\n")
    return 0


if __name__ == "__main__":
    main()
