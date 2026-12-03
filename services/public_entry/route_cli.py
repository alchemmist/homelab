"""Render reviewed owners directly from their Git/Helm inputs, never from the cluster."""

import argparse
import importlib
import subprocess
import sys

import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from ci.quality.closed_status_owner import owner_objects as status_objects
from services.public_entry.route_bundle import compose

ADAPTERS = {
    "blog": "blog",
    "monori": "monori",
    "wishlist": "wishlist",
    "lms": "lms",
    "format-quorum": "format_quorum",
    "wiki-runtime": "wiki",
    "status": "status",
    "remark42": "remark42",
    "img-proxy": "img_proxy",
    "umami": "umami",
    "pr-agent": "pr_agent",
    "venice-api": "venice",
}
OWNERS = tuple(ADAPTERS)


def main(argv: list[str] | None = None) -> int:
    """Render the requested fixture or return a nonzero validation status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", action="append", required=True, choices=OWNERS)
    owners = parser.parse_args(argv).owner
    if len(set(owners)) != len(owners):
        parser.error("duplicate owner")
    stage = "catalog"
    try:
        catalog = yaml.safe_load(CATALOG.read_text())
        fragments = []
        for owner in owners:
            stage = f"owner {owner}"
            adapter = importlib.import_module(f"services.public_entry.routes.{ADAPTERS[owner]}")
            objects = status_objects() if owner == "status" else owner_render(owner=owner)
            fragments.append(adapter.compile_route(objects, catalog))
        stage = "bundle"
        output = yaml.safe_dump(compose(fragments), sort_keys=True)
    except (ValueError, OSError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.stderr.write(f"Rejected {stage} ({type(exc).__name__}); no routes emitted.\n")
        return 1
    except ImportError:
        sys.stderr.write(f"Internal adapter load failure at {stage}; no routes emitted.\n")
        return 2
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
