"""Reviewed stub for sibling isolated-mode imports of the recovery pin.

Kept in sync with ``tools/private_api_dns/recovery_selection.py``; the
module is imported by bare sibling name in the trusted install directory.
"""

import re
from collections.abc import Callable
from pathlib import Path

HEX64: re.Pattern[str]

def private(path: Path, directory: bool = False) -> None: ...

def recover(
    root: Path,
    region: str,
    pair: "tuple[str, str] | None" = None,
) -> str: ...

def check(bundle: Path, ca: Path, client_ca: Path, region: str) -> None: ...
