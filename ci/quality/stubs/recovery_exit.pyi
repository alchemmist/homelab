"""Reviewed stub for sibling isolated-mode imports of the recovery promoter.

Kept in sync with ``tools/private_api_dns/recovery_exit.py``; the module is
imported by bare sibling name in the trusted install directory.
"""

from collections.abc import Callable, Mapping
from pathlib import Path

def promote(
    root: Path,
    region: str,
    expected_pin: str,
    candidate_digest: str,
    observe: "Callable[[str, Path, str, str], Mapping[str, object] | None]",
) -> str: ...
