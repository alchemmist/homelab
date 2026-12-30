"""Prune old homelab CI images after checking desired and live rollback references."""

import argparse
import concurrent.futures
import datetime as dt
import fcntl
import json
import re
import subprocess
import time
from pathlib import Path
from typing import TypedDict, cast

PAGE_SIZE = 20
RETRY_DELAYS = (0, 5, 20)


class Tag(TypedDict):
    """Harbor tag fields relevant to retention."""

    immutable: bool
    name: str
    push_time: str


class Artifact(TypedDict):
    """Image metadata used by the cleanup checks."""

    id: int
    digest: str
    push_time: str
    type: str
    tags: list[Tag] | None
    labels: list[object] | None
    references: list[dict[str, str]] | None


HOST = "harbor.socrat.alchemmist.xyz"
REPOS = ("spi-triage", "socrat-bot")


def run(*args: str, data: str | None = None) -> str:
    """Capture command output with a bounded timeout."""
    return subprocess.check_output(args, input=data, text=True, timeout=200)


class DeadlockError(RuntimeError):
    """Harbor reported a PostgreSQL transaction deadlock."""


def quota_deadlock(path: str, request_id: str) -> bool:
    """Confirm a masked DELETE error against the exact Harbor core request."""
    if not re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", request_id):
        return False
    logs = run(
        "kubectl",
        "--context",
        "Socrat",
        "-n",
        "harbor",
        "logs",
        "deploy/harbor-core",
        "--since=5m",
        "--tail=500",
    )
    url = f"/api/v2.0/projects/homelab/repositories/{path}"
    return any(
        f'requestID="{request_id}"' in line
        and f'url="{url}"' in line
        and 'middleware="quota"' in line
        and "SQLSTATE 40P01" in line
        for line in logs.splitlines()
    )


def api(path: str, method: str = "GET") -> object:
    """Request Harbor metadata with the configured project robot."""
    robot = json.loads((Path.home() / ".config/homelab/harbor/homelab/agent.json").read_text())
    if robot["name"] != "robot$homelab+agent":
        msg = "Unexpected Harbor identity"
        raise ValueError(msg)
    result = run(
        "curl",
        "-qsS",
        "--write-out",
        "\n%{http_code}:%header{x-request-id}",
        "--max-time",
        "180",
        "--netrc-file",
        "/dev/stdin",
        "-X",
        method,
        f"https://{HOST}/api/v2.0/projects/homelab/repositories/{path}",
        data=f"machine {HOST} login {robot['name']} password {robot['secret']}\n",
    )
    body, status = result.rsplit("\n", 1)
    status, _, request_id = status.partition(":")
    if status == "404" and method == "GET" and "/artifacts/sha256:" in path and "NOT_FOUND" in body:
        return None
    if status == "500" and (
        "SQLSTATE 40P01" in body or (method == "DELETE" and quota_deadlock(path, request_id))
    ):
        raise DeadlockError(path)
    if not status.startswith("2"):
        msg = f"Harbor {method} {path}: HTTP {status}"
        raise RuntimeError(msg)
    payload: object = json.loads(body or "null")
    return payload


def inventory(repo: str) -> list[Artifact]:
    """Read a bounded inventory in newest-first order."""
    items: list[Artifact] = []
    for i in range(1, 201):
        page = api(f"{repo}/artifacts?page_size={PAGE_SIZE}&page={i}&with_accessory=false")
        if not isinstance(page, list):
            raise TypeError(repo)
        items.extend(page)
        if len(page) < PAGE_SIZE:
            if len({x["digest"] for x in items}) != len(items):
                msg = "Inventory changed; retry later"
                raise RuntimeError(msg)
            return sorted(items, key=lambda x: x["push_time"], reverse=True)
    msg = "Inventory too large"
    raise RuntimeError(msg)


def protected() -> set[str]:
    """Collect desired and live rollback references."""
    run(
        "git",
        "fetch",
        "-q",
        "--no-prune",
        "--no-write-fetch-head",
        "origin",
        "main:refs/harbor-cleanup/main",
    )
    refs = run(
        "git",
        "grep",
        "-hE",
        "sha256:|[0-9a-f]{40}",
        "refs/harbor-cleanup/main",
        "--",
        "deploy",
        "charts",
    )
    refs += run(
        "kubectl",
        "--context",
        "Socrat",
        "get",
        "deploy,sts,ds,rs,job,cronjob,pod,controllerrevision,applications.argoproj.io",
        "-A",
        "-o",
        "json",
    )
    return set(re.findall(r"sha256:[a-f0-9]{64}|[a-f0-9]{40}", refs))


def eligible(item: Artifact, pins: set[str], cutoff: dt.datetime) -> bool:
    """Check image retention rules against current references."""
    tags = item.get("tags") or []
    if item["type"] != "IMAGE" or item.get("labels") or len(tags) > 1:
        return False
    if tags and (
        tags[0]["immutable"]
        or not re.fullmatch("[a-f0-9]{40}", tags[0]["name"])
        or tags[0]["name"] in pins
    ):
        return False
    if item["digest"] in pins or any(
        r["child_digest"] in pins for r in item.get("references") or []
    ):
        return False
    return all(
        dt.datetime.fromisoformat(timestamp) < cutoff
        for timestamp in [item["push_time"], *(tag["push_time"] for tag in tags)]
    )


def remove(repo: str, old: Artifact, pins: set[str], cutoff: dt.datetime) -> None:
    """Revalidate before every attempt; only retry confirmed transaction deadlocks."""
    path = f"{repo}/artifacts/{old['digest']}"
    for delay in RETRY_DELAYS:
        if delay:
            time.sleep(delay)
            pins.update(protected())
        current = cast("Artifact | None", api(path))
        if current is None:
            print("Already absent", path, flush=True)
            return
        if (
            current["id"] != old["id"]
            or current["tags"] != old["tags"]
            or not eligible(current, pins, cutoff)
        ):
            return
        try:
            api(path, "DELETE")
        except DeadlockError:
            print("Deadlock", path, flush=True)
            if delay == RETRY_DELAYS[-1]:
                raise
        else:
            print("Deleted", repo, old["digest"], flush=True)
            return


def main() -> None:
    """Serialize manual and scheduled runs on this operator host."""
    lock = Path.home() / ".config/homelab/harbor/homelab/cleanup.lock"
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cleanup()


def cleanup() -> None:
    """Report candidates and delete only on explicit request."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=14)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        inventories = dict(zip(REPOS, pool.map(inventory, REPOS), strict=True))
    pins = protected()
    for repo, items in inventories.items():
        children = {r["child_digest"] for x in items for r in x.get("references") or []}
        pins.update(x["digest"] for x in [a for a in items if a.get("tags")][:10])
        candidates = [
            x for x in items[10:] if x["digest"] not in children and eligible(x, pins, cutoff)
        ]
        print(repo, len(items), "candidates", len(candidates), flush=True)
        if not args.apply:
            continue

        for i, old in enumerate(candidates):
            if i % 25 == 0:
                pins.update(protected())
            remove(repo, old, pins, cutoff)


if __name__ == "__main__":
    main()
