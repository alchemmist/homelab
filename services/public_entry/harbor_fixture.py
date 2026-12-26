"""Render Harbor's private five-path rehearsal, not provider exclusivity evidence."""

import argparse
import subprocess
import sys

import yaml

from ci.quality.closed_harbor_paths import (
    compile_fixture,
    owner_command,
    owner_settings,
)
from ci.quality.closed_root_backend import view
from ci.quality.closed_root_owners import CATALOG
from ci.quality.common import command
from services.public_entry.route_bundle import Sections, compose


def render(*, source_strict: bool) -> dict[str, Sections]:
    """Use the reviewed checkout; never query Harbor or infer live prefix mode."""
    if source_strict is not False:
        message = "unsupported Harbor prefix mode"
        raise ValueError(message)
    result = command(owner_command(), stdin=owner_settings(), timeout=60)
    objects = [doc for doc in yaml.safe_load_all(result.stdout) if doc is not None]
    for doc in objects:
        kind = doc["kind"]
        if kind in {
            "IngressRoute",
            "IngressRouteTCP",
            "HTTPRoute",
            "TLSRoute",
            "TCPRoute",
            "GRPCRoute",
        }:
            message = "additional Harbor route owner"
            raise ValueError(message)
        reviewed = kind == "Ingress" or (
            kind == "Service"
            and doc["metadata"]["name"] in {"harbor-portal", "harbor-core"}
        )
        expected_api = "v1" if kind == "Service" else "networking.k8s.io/v1"
        if reviewed and (
            "deletionTimestamp" in doc["metadata"] or doc["apiVersion"] != expected_api
        ):
            message = "unsupported Harbor route object"
            raise ValueError(message)
    fragment = compile_fixture(
        objects, yaml.safe_load(CATALOG.read_text()), source_strict=source_strict
    )
    for router in view(view(fragment["http"])["routers"]).values():
        view(router)["entryPoints"] = ["websecure"]
    return compose([fragment])


def main(argv: list[str] | None = None) -> int:
    """Emit all five routes or no output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-prefix-mode", required=True, choices=["literal"])
    parser.parse_args(argv)
    try:
        graph = render(source_strict=False)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as exc:
        sys.stderr.write(
            f"Rejected Harbor route ({type(exc).__name__}); no routes emitted.\n"
        )
        return 1
    sys.stdout.write(yaml.safe_dump(graph, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
