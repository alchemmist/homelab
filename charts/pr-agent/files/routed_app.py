"""Share two review slots and persistent PR assignments across Gunicorn workers."""

import asyncio
import fcntl
import sqlite3
import time
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from pr_agent.servers import github_app
from pr_agent.tools.pr_reviewer import PRReviewer

app = github_app.app
_original = PRReviewer.run
_state = Path("/var/lib/pr-routing")


def review_key(url: str) -> str:
    """Normalize GitHub API and browser URLs without storing repository names."""
    owner, repo, _, number = urlsplit(url).path.rstrip("/").lower().split("/")[-4:]
    return sha256(f"{owner}/{repo}#{number}".encode()).hexdigest()


@contextmanager
def try_slot(key: str):
    """Serialize assignment only; the OS releases model locks on worker exit."""
    with (_state / "assign.lock").open("a") as gate:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        slot = None
        try:
            with closing(sqlite3.connect(_state / "routes.db")) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS routes (id TEXT PRIMARY KEY, model INTEGER NOT NULL)"
                )
                row = db.execute(
                    "SELECT model FROM routes WHERE id=?", (key,)
                ).fetchone()
                first = int(key[:2], 16) % 2
                for index in row or (first, 1 - first):
                    candidate = (_state / f"{index}.lock").open("a")
                    try:
                        fcntl.flock(candidate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        candidate.close()
                        continue
                    slot = candidate
                    if not row:
                        db.execute("INSERT INTO routes VALUES (?, ?)", (key, index))
                    break
            fcntl.flock(gate, fcntl.LOCK_UN)
            yield index if slot else None
        finally:
            if slot:
                slot.close()


async def routed_review(self):
    """Wait asynchronously for an eligible primary; retain upstream fallback behavior."""
    key = review_key(self.pr_url)
    settings = github_app.context["settings"]
    primary = settings.config.model
    configured = settings.config.fallback_models
    if not configured:
        return await _original(self)
    retries = configured.split(",") if isinstance(configured, str) else list(configured)
    started = time.monotonic()
    while True:
        with try_slot(key) as index:
            if index is not None:
                acquired = time.monotonic()
                try:
                    if index:
                        settings.set("CONFIG.MODEL", retries[0])
                        settings.set("CONFIG.FALLBACK_MODELS", [primary] * len(retries))
                    return await _original(self)
                finally:
                    if index:
                        settings.set("CONFIG.MODEL", primary)
                        settings.set("CONFIG.FALLBACK_MODELS", configured)
                    github_app.get_logger().info(
                        f"Review slot={index} wait_seconds={acquired - started:.2f} "
                        f"run_seconds={time.monotonic() - acquired:.2f}"
                    )
        await asyncio.sleep(1)


PRReviewer.run = routed_review
