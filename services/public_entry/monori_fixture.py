"""Render, but never install, one namespace-bound disposable Monori file runtime."""

import argparse
import sys
from pathlib import Path

import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from ci.quality.common import command
from services.public_entry.route_bundle import compose
from services.public_entry.routes.monori import compile_route

SITES = {"home": "socrat-0", "nl": "socrat-2", "moscow": "socrat-4"}
CHART = Path(__file__).resolve().parents[2] / "deploy/public-web/file-runtime"


def render(site: str, *, allow_frontend: bool = False) -> str:
    """Compile reviewed manifests without contacting a cluster.

    Isolation policies are emitted before the workload for
    first-time consumers.
    """
    node = SITES[site]
    namespace = f"public-file-fixture-monori-{site}"
    routes = compose(
        [compile_route(owner_render(owner="monori"), yaml.safe_load(CATALOG.read_text()))]
    )
    chart = command(
        [
            "helm",
            "template",
            "monori",
            str(CHART),
            "--namespace",
            namespace,
            "--set",
            "enabled=true,disposableFixture=true,fixtureSecretName=monori-disposable-tls,"
            f"routeConfigMapName=monori-compiled,nodeName={node},monoriFixtureEgress={str(allow_frontend).lower()}",
        ]
    ).stdout
    docs: list[object] = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"namespace": namespace, "name": "monori-compiled"},
            "data": {"routes.yaml": yaml.safe_dump(routes)},
        }
    ]
    docs.extend(yaml.safe_load_all(chart))
    checked = []
    for doc in docs:
        if (
            not isinstance(doc, dict)
            or not isinstance(doc.get("metadata"), dict)
            or doc.get("kind") not in {"ConfigMap", "Deployment", "Service", "NetworkPolicy"}
            or doc["metadata"].get("namespace") != namespace
        ):
            message = "unexpected fixture resource"
            raise ValueError(message)
        checked.append(doc)
    runtime = "monori-file-runtime"
    expected = {
        ("v1", "ConfigMap", "monori-compiled"),
        ("v1", "ConfigMap", runtime + "-tls"),
        ("v1", "Service", runtime),
        ("apps/v1", "Deployment", runtime),
        ("networking.k8s.io/v1", "NetworkPolicy", runtime),
        ("networking.k8s.io/v1", "NetworkPolicy", runtime + "-monori-egress"),
    }
    for doc in checked:
        identity = (doc.get("apiVersion"), doc["kind"], doc["metadata"].get("name"))
        if not all(isinstance(part, str) for part in identity) or identity not in expected:
            message = "unexpected fixture resource"
            raise ValueError(message)
        expected.remove(identity)
    if expected:
        message = "unexpected fixture resource"
        raise ValueError(message)
    checked.sort(
        key=lambda doc: {
            "NetworkPolicy": 0,
            "ConfigMap": 1,
            "Service": 2,
            "Deployment": 3,
        }[doc["kind"]]
    )
    return yaml.safe_dump_all(checked, explicit_start=True)


def main(argv: list[str] | None = None) -> int:
    """Render the requested fixture or return a nonzero validation status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", choices=SITES, required=True)
    parser.add_argument("--allow-frontend", action="store_true")
    args = parser.parse_args(argv)
    sys.stdout.write(render(args.site, allow_frontend=args.allow_frontend))
    return 0


if __name__ == "__main__":
    main()
