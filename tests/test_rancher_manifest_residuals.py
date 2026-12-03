"""Pin the Rancher residual findings evidence."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path) -> list[object]:
    return list(yaml.safe_load_all(path.read_text()))


def mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def strings(value: object) -> list[str]:
    assert isinstance(value, list)
    assert all(isinstance(item, str) for item in value)
    return value


def first(items: list[object], kind: str, name: str) -> dict[str, object]:
    return next(
        mapping(doc)
        for doc in items
        if isinstance(doc, dict)
        and mapping(doc).get("kind") == kind
        and mapping(mapping(doc)["metadata"]).get("name") == name
    )


def test_rancher_hook_jobs_use_hook_delete_policy_without_ttl() -> None:
    for path, name in [
        ("charts/rancher/templates/post-delete-hook-job.yaml", "rancher-post-delete"),
        ("charts/rancher/templates/pre-upgrade-hook-job.yaml", "rancher-pre-upgrade"),
    ]:
        source = (ROOT / path).read_text()
        policy = '"helm.sh/hook-delete-policy": before-hook-creation,hook-succeeded'
        expected_name = name.replace("rancher-", '{{ template "rancher.fullname" . }}-')
        assert policy in source, path
        assert "ttlSecondsAfterFinished" not in source, path
        assert expected_name in source, path


def test_observer_membership_uses_cronjob_ttl_and_history_limits() -> None:
    source = (
        ROOT / "deploy/platform/rancher/public-entry/templates/observer-membership.yaml"
    ).read_text()
    assert "kind: CronJob" in source
    assert "successfulJobsHistoryLimit: 1" in source
    assert "failedJobsHistoryLimit: 2" in source
    assert "ttlSecondsAfterFinished: 600" in source


def test_rancher_application_has_post_delete_finalizers() -> None:
    app = first(load(ROOT / "deploy/argocd/apps/rancher.yaml"), "Application", "rancher")
    finalizers = strings(mapping(mapping(app)["metadata"])["finalizers"])
    assert "post-delete-finalizer.argocd.argoproj.io" in finalizers
    assert "post-delete-finalizer.argocd.argoproj.io/cleanup" in finalizers


def test_rancher_residual_doc_exists() -> None:
    doc = ROOT / "docs/quality/rancher-manifest-residuals.md"
    assert doc.is_file()
    text = doc.read_text()
    for needle in [
        "rancher-post-delete",
        "rancher-pre-upgrade",
        "observer-membership",
        "before-hook-creation,hook-succeeded",
    ]:
        assert needle in text
