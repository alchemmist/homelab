"""Reject additional GitHub workflows outside the compiler-owned graph.

LEGACY holds transitional dispatch/schedule entry points, not
required PR checks. Remove each exception when its trusted
operational trigger is supported by the provider.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GENERATED = {
    "quality-graph.yml",
    "quality-graph-push.yml",
    "quality-graph-publish.yml",
    "quality-graph-push-check.yml",
}
RELEASE_PUSH = {
    f"{service}-release.yml": {
        "branches": ["main"],
        "paths": [f"services/{directory}/**", f".github/workflows/{service}-release.yml"],
    }
    for service, directory in {
        "spi": "spi",
        "moex": "moex",
        "socrat-bot": "socrat-bot",
        "socrat-compute": "socrat-compute",
        "authwall": "authwall",
        "bot-publisher": "bot_publishers",
    }.items()
}
LEGACY = {
    "ci-cleanup.yml",
    "entrance-renewal-wire.yml",
    "issued-entrance-wire.yml",
    "public-route-witness.yml",
    "runner-entrance-loss.yml",
    "syncthing-browser-wire.yml",
    *RELEASE_PUSH,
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


def validate_cleanup(triggers: object) -> None:
    """Keep the maintenance workflow off the PR validation path."""
    closed = {"types": ["closed"], "branches": ["main"]}
    if not isinstance(triggers, dict) or triggers.get("pull_request") != closed:
        msg = "Cleanup must only handle closed PRs targeting main"
        raise SystemExit(msg)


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
        if name == "ci-cleanup.yml":
            expected.update({"pull_request", "schedule"})
            validate_cleanup(triggers)
        if name in RELEASE_PUSH:
            expected.add("push")
            if not isinstance(triggers, dict) or triggers.get("push") != RELEASE_PUSH[name]:
                msg = f"Release push trigger drift in {name}"
                raise SystemExit(msg)
        if events != expected:
            msg = f"Non-QG event trigger drift in {name}: {sorted(events)}"
            raise SystemExit(msg)


if __name__ == "__main__":
    main()
