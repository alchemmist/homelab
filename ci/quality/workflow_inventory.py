"""Reject additional GitHub workflows outside the compiler-owned graph.

LEGACY holds transitional dispatch/schedule entry points, not
required PR checks. Remove each exception when its trusted
operational trigger is supported by the provider.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GENERATED = {"quality-graph.yml", "quality-graph-push.yml", "quality-graph-publish.yml"}
LEGACY = {
    "entrance-renewal-wire.yml",
    "issued-entrance-wire.yml",
    "public-route-witness.yml",
    "runner-entrance-loss.yml",
    "syncthing-browser-wire.yml",
    "spi-release.yml",
}


def main() -> None:
    """Validate operational triggers independently of generated CI."""
    seen = {
        p.name
        for p in (ROOT / ".github/workflows").iterdir()
        if p.suffix.lower() in {".yaml", ".yml"}
    }
    if diff := seen ^ (GENERATED | LEGACY):
        msg = f"Workflow inventory drift: {sorted(diff)}; declare CI in qg.yaml"
        raise SystemExit(msg)

    for name in LEGACY:
        data = yaml.load((ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader)
        triggers = data["on"]
        events = {triggers} if isinstance(triggers, str) else set(triggers)
        expected = {"workflow_dispatch"}
        if name == "entrance-renewal-wire.yml":
            expected.add("schedule")
        if name == "spi-release.yml":
            expected.add("push")
            if not isinstance(triggers, dict) or triggers.get("push") != {"branches": ["main"]}:
                raise SystemExit("SPI release must only publish from pushes to main")
        if events != expected:
            msg = f"Non-QG event trigger drift in {name}: {sorted(events)}"
            raise SystemExit(msg)


if __name__ == "__main__":
    main()
