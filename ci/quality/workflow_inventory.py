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
    "moex-release.yml",
}


def workflow_events(path: Path) -> object:
    """Keep plain keys such as `on` as text, without permitting unsafe constructors."""
    loader = yaml.SafeLoader(path.read_text())
    loader.yaml_implicit_resolvers = {}
    try:
        document = loader.get_single_data()
    finally:
        loader.dispose()
    return document["on"]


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
        triggers = workflow_events(ROOT / ".github/workflows" / name)
        if isinstance(triggers, str):
            events = {triggers}
        elif isinstance(triggers, (dict, list)):
            events = set(triggers)
        else:
            msg = f"Invalid workflow trigger declaration in {name}"
            raise SystemExit(msg)
        expected = {"workflow_dispatch"}
        if name == "entrance-renewal-wire.yml":
            expected.add("schedule")
        if name == "spi-release.yml":
            expected.add("push")
            if not isinstance(triggers, dict) or triggers.get("push") != {"branches": ["main"]}:
                msg = "SPI release must only publish from pushes to main"
                raise SystemExit(msg)
        if name == "moex-release.yml":
            expected.add("push")
            push = {
                "branches": ["main"],
                "paths": ["services/moex/**", ".github/workflows/moex-release.yml"],
            }
            if not isinstance(triggers, dict) or triggers.get("push") != push:
                msg = "MOEX release must only publish from relevant pushes to main"
                raise SystemExit(msg)
        if events != expected:
            msg = f"Non-QG event trigger drift in {name}: {sorted(events)}"
            raise SystemExit(msg)


if __name__ == "__main__":
    main()
