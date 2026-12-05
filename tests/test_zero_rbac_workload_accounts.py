"""Rendered lms/schoolbot/umami identity: dedicated zero-RBAC account, no token mount.

Each of these three releases declared no ServiceAccount, so its Pod ran with the
namespace ``default`` account and whatever token automount that account happens to
have. Nothing in any of the three chart contracts uses the Kubernetes API, so each
release now renders its own bare account and disables automount on the Pod. These
assertions pin the switch and pin the things the switch must not disturb.
"""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

# release name -> (chart dir, extra helm args, workload kind, workload name)
CASES = {
    "lms": ("charts/lms", ("-f", "deploy/lms/values.yaml"), "Deployment", "lms"),
    "schoolbot": (
        "charts/schoolbot",
        ("-f", "deploy/schoolbot/values.yaml"),
        "Deployment",
        "schoolbot",
    ),
    "umami": ("charts/umami", (), "Deployment", "umami"),
}


def _objects(release: str) -> list[dict[str, object]]:
    chart, extra, _, _ = CASES[release]
    rendered = subprocess.check_output(
        ["helm", "template", release, str(ROOT / chart), "--namespace", release, *extra],
        text=True,
    )
    return [item for item in yaml.safe_load_all(rendered) if isinstance(item, dict)]


def _pod_spec(release: str) -> dict[str, object]:
    _, _, kind, name = CASES[release]
    objects = _objects(release)
    workload = next(
        item
        for item in objects
        if item["kind"] == kind and item["metadata"]["name"] == name
    )
    return workload["spec"]["template"]["spec"]


def test_each_release_renders_its_own_non_automounting_account() -> None:
    """The account exists, is namespace-pinned, and self-mounts nothing."""
    for release in sorted(CASES):
        objects = _objects(release)
        accounts = [item for item in objects if item["kind"] == "ServiceAccount"]
        assert [item["metadata"]["name"] for item in accounts] == [release], release
        account = accounts[0]
        assert account["metadata"]["namespace"] == release, release
        assert account["automountServiceAccountToken"] is False, release


def test_each_pod_names_the_account_and_disables_automount() -> None:
    for release in sorted(CASES):
        pod = _pod_spec(release)
        assert pod["serviceAccountName"] == release, release
        assert pod["automountServiceAccountToken"] is False, release


def test_no_rbac_objects_in_any_render() -> None:
    """A rendered release must not create Role/RoleBinding/ClusterRole objects."""
    for release in sorted(CASES):
        kinds = {str(item["kind"]) for item in _objects(release)}
        for rbac in ("Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding"):
            assert rbac not in kinds, (release, sorted(kinds))


def test_identity_switch_left_workload_contracts_intact() -> None:
    """Only identity plumbing changed: credentials, mounts, probes, placement."""
    lms = _pod_spec("lms")
    lms_container = lms["containers"][0]
    # Credentials still arrive per-key from the externally owned Secret.
    refs = {
        (entry["valueFrom"]["secretKeyRef"]["name"], entry["valueFrom"]["secretKeyRef"]["key"])
        for entry in lms_container["env"]
        if "valueFrom" in entry and "secretKeyRef" in entry["valueFrom"]
    }
    assert ("lms-pg-common", "LMS_DATABASE_URL") in refs
    assert ("socrat-authentik-lms", "client-secret") in refs
    # Volume mounts and fsGroup are untouched.
    assert [mount["name"] for mount in lms_container["volumeMounts"]]
    assert lms["securityContext"] == {"fsGroup": 10001, "fsGroupChangePolicy": "OnRootMismatch"}
    assert lms_container["readinessProbe"]["httpGet"]["path"] == "/healthz"

    schoolbot = _pod_spec("schoolbot")
    schoolbot_container = schoolbot["containers"][0]
    # The pinned non-root identity and the three probes stay as they were.
    assert schoolbot["securityContext"]["runAsNonRoot"] is True
    assert schoolbot["securityContext"]["runAsUser"] == 10001
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        assert schoolbot_container[probe]["httpGet"]["path"] == "/api/health", probe
    assert schoolbot_container["volumeMounts"] == [
        {"name": "attachments", "mountPath": "/data/attachments"}
    ]

    umami = _pod_spec("umami")
    umami_container = umami["containers"][0]
    # envFrom on the externally owned Secret, the CA mount and both probes stay.
    assert umami_container["envFrom"] == [{"secretRef": {"name": "umami-env"}}]
    assert umami_container["volumeMounts"] == [
        {"name": "pg-ca", "mountPath": "/etc/pg-common", "readOnly": True}
    ]
    for probe in ("livenessProbe", "readinessProbe"):
        assert umami_container[probe]["httpGet"]["path"] == "/api/heartbeat", probe
    assert umami["nodeSelector"] == {"kubernetes.io/hostname": "socrat-5"}
