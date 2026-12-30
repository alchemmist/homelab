"""Prevent a finished Job TTL from becoming an accidental Argo self-heal schedule."""

from collections.abc import Iterator

import pytest
import yaml

from ci.quality.charts import argocd_targets, render
from ci.quality.closed_root_backend import entries, view
from ci.quality.common import ROOT

ARGO_PHASES = {"PreSync", "Sync", "PostSync", "SyncFail", "PostDelete"}
HELM_PHASES = {
    "pre-install",
    "pre-upgrade",
    "post-install",
    "post-upgrade",
    "post-delete",
}


def _recognized(value: object, phases: set[str]) -> bool:
    """Reject empty, mixed or misspelled lifecycle annotations."""
    return isinstance(value, str) and all(part.strip() in phases for part in value.split(","))


def _resources(doc: dict[str, object]) -> Iterator[dict[str, object]]:
    """Expand rendered Lists without descending into controller templates."""
    if doc.get("kind") == "List":
        for item in entries(doc["items"]):
            yield from _resources(view(item))
    else:
        yield doc


def _ttl_conflict(doc: dict[str, object]) -> bool:
    """Check only desired standalone Jobs; child Jobs have a different lifecycle."""
    if doc.get("kind") != "Job" or view(doc["spec"]).get("ttlSecondsAfterFinished") is None:
        return False
    annotations = view(view(doc["metadata"]).get("annotations") or {})
    if "argocd.argoproj.io/hook" in annotations:
        return not _recognized(annotations["argocd.argoproj.io/hook"], ARGO_PHASES)
    return not _recognized(annotations.get("helm.sh/hook"), HELM_PHASES)


def test_self_healing_applications_do_not_recreate_expiring_jobs() -> None:
    """Inspect local charts with the actual Application release names and overrides."""
    checked: set[str] = set()
    conflicts: list[tuple[str, object]] = []
    targets = [target for target in argocd_targets()[0] if target["source"] != "kosm.toml"]
    manual: set[str] = set()
    disabled: set[str] = set()
    for target in targets:
        assert {"id", "source", "release"} <= target.keys(), target.keys()
        app = yaml.safe_load((ROOT / target["source"]).read_text())
        assert isinstance(app, dict) and isinstance(app.get("spec"), dict), target["source"]
        policy = view(view(app["spec"]).get("syncPolicy") or {})
        automated = view(policy.get("automated") or {})
        if "automated" not in policy:
            manual.add(target["id"])
            continue
        if automated.get("enabled") is False:
            disabled.add(target["id"])
            continue
        if not automated.get("selfHeal"):
            continue
        docs = render(target)
        assert docs is not None, target["id"]
        checked.add(target["id"])
        conflicts.extend(
            (target["id"], view(doc["metadata"]).get("name"))
            for root in docs
            for doc in _resources(root)
            if _ttl_conflict(doc)
        )
    assert manual == {
        "boardgames-dev-0",
        "monori-prestable-0",
        "rabbitmq-platform-0",
        "rustfs-0",
        "x-ui-0",
    }
    assert disabled == {"cats-0"}
    assert checked == {target["id"] for target in targets} - manual - disabled
    assert len(checked) >= 53
    assert not conflicts, conflicts


@pytest.mark.parametrize(
    ("annotations", "conflict"),
    [
        ({}, True),
        ({"argocd.argoproj.io/hook": ","}, True),
        ({"argocd.argoproj.io/hook": " "}, True),
        ({"argocd.argoproj.io/hook": "PreSync,"}, True),
        ({"helm.sh/hook": "post-install, "}, True),
        ({"argocd.argoproj.io/hook-delete-policy": "HookSucceeded"}, True),
        ({"argocd.argoproj.io/hook": "PreSync"}, False),
        ({"helm.sh/hook": "post-install,post-upgrade"}, False),
        ({"helm.sh/hook": "test"}, True),
        ({"argocd.argoproj.io/hook": "PreSyn", "helm.sh/hook": "pre-install"}, True),
    ],
)
def test_hook_contract(annotations: dict[str, str], *, conflict: bool) -> None:
    """Zero seconds is a real TTL, and a deletion policy alone does not make a hook."""
    doc: dict[str, object] = {
        "kind": "Job",
        "metadata": {"annotations": annotations},
        "spec": {"ttlSecondsAfterFinished": 0},
    }
    assert _ttl_conflict(doc) is conflict
    assert not _ttl_conflict({**doc, "spec": {}})
    assert not _ttl_conflict({**doc, "kind": "CronJob"})


def test_rendered_list_jobs() -> None:
    """Preserve the actual Job name when a List wraps several resource kinds."""
    job = {
        "kind": "Job",
        "metadata": {"name": "expires"},
        "spec": {"ttlSecondsAfterFinished": 0},
    }
    group = {"kind": "List", "items": [{**job, "kind": "CronJob"}, job]}
    docs = _resources({"kind": "List", "items": [group]})
    assert [view(doc["metadata"])["name"] for doc in docs if _ttl_conflict(doc)] == ["expires"]
