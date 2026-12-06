"""Typed surface of the watchdog runtime voter admission helpers."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def exclusive(path: Path, expected: tuple[object, ...]) -> Iterator[None]:
    """Open the commissioned admission lock without waiting or replacing."""
    ...
