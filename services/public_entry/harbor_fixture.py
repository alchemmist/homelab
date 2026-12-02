"""Render Harbor's private five-path rehearsal, not provider exclusivity evidence."""

import argparse
import subprocess
import sys

import yaml

from ci.quality.closed_harbor_paths import compile_fixture, owner_command
from ci.quality.public_web import CATALOG
from services.public_entry.route_bundle import compose


def render(*, source_strict: bool) -> dict:
    """Use the reviewed checkout; never query Harbor or infer live prefix mode."""
    if source_strict is not False:
        raise ValueError("unsupported Harbor prefix mode")
    result = subprocess.run(
        owner_command(), capture_output=True, check=True, timeout=60
    )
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
            raise ValueError("additional Harbor route owner")
        if kind == "Ingress" or (
            kind == "Service"
            and doc["metadata"]["name"] in {"harbor-portal", "harbor-core"}
        ):
            if "deletionTimestamp" in doc["metadata"] or doc["apiVersion"] != (
                "v1" if kind == "Service" else "networking.k8s.io/v1"
            ):
                raise ValueError("unsupported Harbor route object")
    fragment = compile_fixture(
        objects, yaml.safe_load(CATALOG.read_text()), source_strict=source_strict
    )
    for router in fragment["http"]["routers"].values():
        router["entryPoints"] = ["websecure"]
    return compose([fragment])


def main(argv=None):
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
        OSError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as exc:
        print(
            f"Rejected Harbor route ({type(exc).__name__}); no routes emitted.",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(yaml.safe_dump(graph, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
