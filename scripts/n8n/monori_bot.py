"""Bind only a reviewed Header Auth reference for one explicit Monori transport."""

import json
from pathlib import Path


def binding(args: list[str]) -> tuple[str, dict[str, str]]:
    """Never infer an API credential from a different workflow's delivery node."""
    modes = [arg[2:] for arg in args if arg in ("--amqp", "--http")]
    if len(modes) != 1:
        msg = "Choose exactly one of --amqp and --http after incident drain"
        raise ValueError(msg)
    mode = modes[0]
    path = Path.home() / ".config/n8n" / f"monori-bot-{mode}.json"
    ref = json.loads(path.read_text())
    if set(ref) != {"id", "name"} or not all(isinstance(s, str) and s for s in ref.values()):
        raise ValueError
    return mode, {"id": ref["id"], "name": ref["name"]}
