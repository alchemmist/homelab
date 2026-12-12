"""Reviewed stub for sibling isolated-mode imports of the staging checker.

``tools/private_api_dns`` scripts are copied flat into the trusted install
directory and invoked with ``python3 -I``, so sibling modules import each
other by bare name; mypy resolves those through this stub, kept in sync
with ``tools/private_api_dns/stage_leaf.py``.
"""

from pathlib import Path

def check(bundle: Path, ca: Path, client_ca: Path, region: str) -> None: ...

def run(args: "list[str | Path]") -> bytes: ...
