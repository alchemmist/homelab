"""Prune old homelab CI images after checking desired and live rollback references."""

import argparse
import concurrent.futures
import datetime as dt
import json
import re
import subprocess
from pathlib import Path
from typing import TypedDict, cast

PAGE_SIZE = 20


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


def api(path: str, method: str = "GET") -> object:
    """Request Harbor metadata with the configured project robot."""
    robot = json.loads((Path.home() / ".config/homelab/harbor/homelab/agent.json").read_text())
    if robot["name"] != "robot$homelab+agent":
        msg = "Unexpected Harbor identity"
        raise ValueError(msg)
    result = run(
        "curl",
        "-qfsS",
        "--max-time",
        "180",
        "--netrc-file",
        "/dev/stdin",
        "-X",
        method,
        f"https://{HOST}/api/v2.0/projects/homelab/repositories/{path}",
        data=f"machine {HOST} login {robot['name']} password {robot['secret']}\n",
    )
    payload: object = json.loads(result or "null")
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


def main() -> None:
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

        def remove(old: Artifact, repo: str = repo) -> None:
            path = f"{repo}/artifacts/{old['digest']}"
            current: Artifact = cast("Artifact", api(path))
            if (
                current["id"] == old["id"]
                and current["tags"] == old["tags"]
                and eligible(current, pins, cutoff)
            ):
                api(path, "DELETE")
                print("Deleted", repo, old["digest"], flush=True)

        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            for i in range(0, len(candidates), 25):
                pins.update(protected())
                list(pool.map(remove, candidates[i : i + 25]))


if __name__ == "__main__":
    main()
