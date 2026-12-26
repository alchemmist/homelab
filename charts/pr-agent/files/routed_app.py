"""Share model capacity and PR affinity across the GitHub App workers."""

import asyncio
import fcntl
import json
import os
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from functools import partial
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit


class Completion(Protocol):
    """Review completion called with a named model."""

    async def __call__(self, *, model: str, **kwargs: object) -> object:
        """Complete one model request."""
        ...


class Handler(Protocol):
    """Mutable request-scoped completion hook."""

    chat_completion: Completion


class Reviewer(Protocol):
    """PR Agent attributes used by the routing adapter."""

    pr_url: str
    ai_handler: Handler


LiteLLMAIHandler = import_module("pr_agent.algo.ai_handlers.litellm_ai_handler").LiteLLMAIHandler
github_app = import_module("pr_agent.servers.github_app")
PRReviewer = import_module("pr_agent.tools.pr_reviewer").PRReviewer
_COOLDOWN_SECONDS = 60

app = github_app.app
_original = PRReviewer.run
_chat = LiteLLMAIHandler.chat_completion
_state = Path("/var/lib/pr-routing")
_capacity = (2, 3)


def review_key(url: str) -> str:
    """Normalize API and browser URLs without storing repository names."""
    owner, repo, _, number = urlsplit(url).path.rstrip("/").lower().split("/")[-4:]
    return sha256(f"{owner}/{repo}#{number}".encode()).hexdigest()


def lock(stack: ExitStack, name: str) -> bool:
    """Keep the advisory lock until the owning stack or worker exits."""
    handle = (_state / name).open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return False
    stack.enter_context(handle)
    return True


def reserve(stack: ExitStack, model: int) -> bool:
    """Bound primary and fallback attempts against the same physical capacity."""
    return any(lock(stack, f"model-{model}-{n}") for n in range(_capacity[model]))


def cooling() -> bool:
    """Temporarily prefer Muse after a Venice transport or admission failure."""
    try:
        return time.time() - (_state / "venice-failure").stat().st_mtime < _COOLDOWN_SECONDS
    except FileNotFoundError:
        return False


@contextmanager
def try_slot(key: str) -> Iterator[tuple[int, ExitStack] | None]:
    """Keep the PR locked across retries, even while switching models."""
    with ExitStack() as review, ExitStack() as capacity:
        if not lock(review, f"pr-{key}"):
            yield None
            return
        chosen = None
        with ExitStack() as gate:
            if lock(gate, "assign.lock"):
                with closing(sqlite3.connect(_state / "routes.db")) as db, db:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS routes "
                        "(id TEXT PRIMARY KEY, model INTEGER NOT NULL)"
                    )
                    row = db.execute("SELECT model FROM routes WHERE id=?", (key,)).fetchone()
                    first = int(int(key[:8], 16) % sum(_capacity) >= _capacity[0])
                    for model in row or (first, 1 - first):
                        if not model and cooling():
                            continue
                        if reserve(capacity, model):
                            chosen = model
                            if not row:
                                db.execute("INSERT INTO routes VALUES (?, ?)", (key, model))
                            break
        yield (chosen, capacity) if chosen is not None else None


async def guarded_call(complete: Callable[[], Awaitable[object]], target: int) -> object:
    """Stop sending pending chunks to a failing Venice bridge."""
    if not target and cooling():
        message = "Venice admission paused after a transport error"
        raise TimeoutError(message)
    try:
        return await complete()
    except Exception as exc:
        if not target and (
            getattr(exc, "status_code", None) in (429, 502)
            or any(
                code in str(exc)
                for code in (
                    "RateLimitError",
                    "BadGatewayError",
                    "429 Too Many Requests",
                    "502 Bad Gateway",
                )
            )
        ):
            (_state / "venice-failure").touch()
        raise


async def wait_for_capacity(stack: ExitStack, target: int) -> None:
    """Poll file locks shared by independent worker processes."""
    while True:
        if reserve(stack, target):
            return
        await asyncio.sleep(1)


async def other_command(self: object, model: str, *args: object, **kwargs: object) -> object:
    """Share slots with description and suggestion calls, including parallel batches."""
    if model == os.environ.get("CONFIG__MODEL"):
        target = 0
    elif model in json.loads(os.environ.get("CONFIG__FALLBACK_MODELS", "[]")):
        target = 1
    else:
        return await _chat(self, model, *args, **kwargs)
    with ExitStack() as stack:
        await wait_for_capacity(stack, target)
        return await guarded_call(partial(_chat, self, model, *args, **kwargs), target)


def bounded_completion(
    complete: Completion, slot: int | None, stack: ExitStack, models: tuple[str, str]
) -> Completion:
    """Serialize concurrent diff chunks and transfer capacity before fallback."""
    serial = asyncio.Lock()

    async def predict(*, model: str, **kwargs: object) -> object:
        nonlocal slot
        async with serial:
            target = models.index(model)
            if target != slot:
                stack.close()
                slot = None
                await wait_for_capacity(stack, target)
                slot = target
            return await guarded_call(partial(complete, model=model, **kwargs), target)

    return predict


async def routed_review(self: Reviewer) -> object:
    """Wait asynchronously for a primary and restore the request settings afterwards."""
    key = review_key(self.pr_url)
    settings = github_app.context["settings"]
    primary = settings.config.model
    configured = settings.config.fallback_models
    if not configured:
        return await _original(self)
    retries = configured.split(",") if isinstance(configured, str) else list(configured)
    started = time.monotonic()
    while True:
        with try_slot(key) as route:
            if route is not None:
                index, stack = route
                complete = self.ai_handler.chat_completion
                self.ai_handler.chat_completion = bounded_completion(
                    partial(_chat, self.ai_handler), index, stack, (primary, retries[0])
                )
                acquired = time.monotonic()
                try:
                    if index:
                        settings.set("CONFIG.MODEL", retries[0])
                        settings.set("CONFIG.FALLBACK_MODELS", [primary] * len(retries))
                    return await _original(self)
                finally:
                    self.ai_handler.chat_completion = complete
                    if index:
                        settings.set("CONFIG.MODEL", primary)
                        settings.set("CONFIG.FALLBACK_MODELS", configured)
                    github_app.get_logger().info(
                        f"Review slot={index} wait_seconds={acquired - started:.2f} "
                        f"run_seconds={time.monotonic() - acquired:.2f}"
                    )
        await asyncio.sleep(1)


LiteLLMAIHandler.chat_completion = other_command
PRReviewer.run = routed_review
