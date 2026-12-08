"""Render the private Argo route only from an explicitly supplied pinned Helm archive."""

import argparse
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from ci.quality import closed_argocd_backend as owner
from ci.quality.public_argocd_tls import ARCHIVE_SHA256
from services.public_entry.route_bundle import Sections, compose

LIMIT = 8 * 1024 * 1024


def render(archive: Path) -> dict[str, Sections]:
    """Verify a bounded archive snapshot before compiling the native HTTPS route.

    Helm and every owner check see the same bytes, even if the
    caller's input path changes. No chart is fetched and Helm
    never resolves dependencies.
    """
    with archive.open("rb") as source:
        data = source.read(LIMIT + 1)
    if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
        message = "unreviewed Argo chart archive"
        raise ValueError(message)
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "argo-cd.tgz"
        snapshot.write_bytes(data)
        owner.verify(snapshot)
    rule = f"Host(`{owner.HOST}`) && PathPrefix(`/`)"
    return compose(
        [
            {
                "http": {
                    "routers": {
                        "argocd-native": {
                            "entryPoints": ["websecure"],
                            "tls": {},
                            "rule": rule,
                            "priority": len(rule.encode()),
                            "service": "argocd-native",
                        }
                    },
                    "services": {
                        "argocd-native": {
                            "loadBalancer": {
                                "passHostHeader": True,
                                "serversTransport": owner.TRANSPORT,
                                "servers": [
                                    {"url": f"https://{owner.SERVER}.argocd.svc.cluster.local:443"}
                                ],
                            }
                        }
                    },
                    "serversTransports": {owner.TRANSPORT: dict(owner.TRANSPORT_SPEC)},
                }
            }
        ]
    )


def main(argv: list[str] | None = None) -> int:
    """Emit one complete route or a bounded rejection message."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    try:
        graph = render(parser.parse_args(argv).archive)
    except (
        RuntimeError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as exc:
        sys.stderr.write(
            f"Rejected Argo archive route ({type(exc).__name__}); no routes emitted.\n"
        )
        return 1
    sys.stdout.write(yaml.safe_dump(graph, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
