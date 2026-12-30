#!/usr/bin/env python3
"""Generate the Socrat Authentik pgAdmin group blueprint."""

import argparse
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "deploy/platform/postgres-platform/database-access.yaml"
BLUEPRINT = ROOT / "deploy/platform/authentik/blueprints/pgadmin-groups.yaml"
DATABASE = re.compile(r"[a-z][a-z0-9_]{0,55}")
RESERVED = {"pgadmin", "pgadmin_wishlist", "template0", "template1"}


def render(inventory: Mapping[str, Sequence[str]]) -> str:
    """Derive unique reader and writer group names from the database inventory."""
    lines = ["version: 1", "metadata:", "  name: Socrat pgAdmin database groups", "entries:"]
    seen: set[str] = set()
    for cluster, databases in sorted(inventory.items()):
        for database in databases:
            if (
                not DATABASE.fullmatch(database)
                or database.startswith("pg_")
                or database in RESERVED
            ):
                message = f"Unsupported pgAdmin database name {database!r}"
                raise ValueError(message)
            key = f"{cluster}-{database}" if database in {"postgres", "app"} else database
            if key in seen:
                message = f"Duplicate pgAdmin database identity {key!r}"
                raise ValueError(message)
            seen.add(key)
            for role in ("reader", "writer"):
                lines.extend(
                    [
                        "  - model: authentik_core.group",
                        "    state: created",
                        f'    identifiers: {{name: "pgadmin-{role}-{key}"}}',
                        "    attrs: {is_superuser: false}",
                    ]
                )
    if not seen:
        lines[-1] += " []"
    return "\n".join(lines) + "\n"


def main() -> int:
    """Write the reviewed asset or verify it against the current inventory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    settings = yaml.safe_load(INVENTORY.read_text())
    output = render(settings["pgadminDatabases"])
    if args.check:
        if BLUEPRINT.read_text() != output:
            parser.error(
                "The Authentik pgAdmin blueprint is stale. Regenerate it before deployment."
            )
    else:
        BLUEPRINT.write_text(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
