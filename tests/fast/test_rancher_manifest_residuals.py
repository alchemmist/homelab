"""Pin the Rancher residual findings evidence."""

from pathlib import Path

import yaml

from ci.quality.charts import render, targets

ROOT = Path(__file__).resolve().parents[2]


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


def test_server_binding_is_still_cluster_admin_and_hooks_are_narrow() -> None:
    """Pin the exact residual the analysis in docs/quality/rancher-server-rbac.md is about.

    If the vendored chart ever narrows the server binding, this fails and the
    analysis must be redone rather than left standing. The hook jobs are
    the counter-example: the same release already grants narrower,
    purpose-built rules when the need is specific.
    """
    target = next(item for item in targets() if item["id"] == "rancher-0")
    documents = render(target)
    assert documents is not None
    objects = [mapping(doc) for doc in documents]
    bindings = [obj for obj in objects if obj["kind"] == "ClusterRoleBinding"]
    by_name = {mapping(obj["metadata"])["name"]: obj for obj in bindings}

    server = by_name["rancher"]
    assert mapping(server["roleRef"])["name"] == "cluster-admin"
    subjects = server["subjects"]
    assert isinstance(subjects, list)
    assert len(subjects) == 1
    subject = mapping(subjects[0])
    assert subject["kind"] == "ServiceAccount"
    assert subject["name"] == "rancher"
    assert subject["namespace"] == "cattle-system"

    for name in ("rancher-post-delete", "rancher-pre-upgrade"):
        narrowed = mapping(by_name[name]["roleRef"])["name"]
        assert narrowed == name, name
        assert narrowed != "cluster-admin", name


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


def test_server_rbac_doc_records_the_current_analysis() -> None:
    """The residual doc keeps stale citations out of the live analysis.

    The v2.15.2 citations that do not exist in v2.15.3 may only appear
    inside the paragraph that corrects them, never as live evidence.
    """
    doc = ROOT / "docs/quality/rancher-server-rbac.md"
    text = doc.read_text()
    for needle in [
        "99ab89e90bf1d048f3f7acf7f05b132bf5a23a8e",
        "cluster-admin",
        "IsAdminGlobalRole",
        "cattle-globalrole",
    ]:
        assert needle in text, needle
    correction = "## Correction to the previous version of this document"
    evidence = "## Scope of this analysis"
    assert correction in text
    assert evidence in text
    correction_body, evidence_body = text.split(evidence, 1)
    for stale in ["escalation.go", "GetEscalatedRole", "UnstructuredObjectFeature"]:
        assert stale in correction_body, stale
        assert stale not in evidence_body, stale
