# Typed surface of the private credential pipe module loaded next to
# run-official-mcp.py; only the token filenames dict and the safe reader
# are consumed.

from pathlib import Path

FILES: dict[str, str]

def read_private(path: Path) -> str: ...
