"""Reviewed stub for sibling isolated-mode imports of the trial driver.

Kept in sync with ``tools/private_api_dns/home_activation_trial.py``; the
module is imported by bare sibling name from the trusted install directory.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

@contextmanager
def generation(
    root: Path,
    leaf: str,
    challenge: str,
    predecessor: object = ...,
    bundle: str = ...,
    shadow: bool = ...,
    systemd: bool = ...,
    restart: bool = ...,
    fault: "str | None" = ...,
) -> Iterator["tuple[object, dict[str, object] | None]"]: ...

def observe(
    root: Path,
    leaf: str,
    challenge: str,
    reload_trial: bool = ...,
    reject_shadow: bool = ...,
    crash_successor: bool = ...,
) -> "dict[str, object] | None": ...
