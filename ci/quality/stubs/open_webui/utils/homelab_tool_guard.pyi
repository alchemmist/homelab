"""Deployed homelab tool guard surface (charts/open-webui/files/tool_guard.py)."""

import asyncio as asyncio
from collections.abc import Mapping

STATE_KEY: str
STOP_MESSAGE: str
MAX_IDENTICAL_FAILURES: int
REPEAT_PERIODS: tuple[int, ...]
REPEAT_CYCLES: int
REPEAT_HISTORY: int
REPEAT_WARN_MESSAGE: str
REPEAT_STOP_MESSAGE: str
NO_PROGRESS_HISTORY: int
NO_PROGRESS_STOP_MESSAGE: str
FETCH_TIMEOUT_SECONDS: int
FETCH_WORKER: str


def guard_stopped(metadata: Mapping[str, object]) -> bool: ...
