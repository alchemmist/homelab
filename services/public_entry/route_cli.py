"""Render reviewed owners directly from their Git/Helm inputs, never from the cluster."""

import argparse
import importlib
import sys

import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.route_bundle import compose

OWNERS = ("blog", "monori", "wishlist", "lms")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", action="append", required=True, choices=OWNERS)
    owners = parser.parse_args(argv).owner
    if len(set(owners)) != len(owners):
        parser.error("duplicate owner")
    try:
        catalog = yaml.safe_load(CATALOG.read_text())
        fragments = [
            importlib.import_module(
                f"services.public_entry.routes.{owner}"
            ).compile_route(owner_render(owner=owner), catalog)
            for owner in owners
        ]
        output = yaml.safe_dump(compose(fragments), sort_keys=True)
    except Exception:
        print("Owner compilation failed; no routes emitted.", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
