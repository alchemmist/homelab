"""Read-only public web catalog location; no compiler or TLS dependencies."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "deploy/public-web/entrances.yaml"
ZONE = "alchemmist.xyz"
