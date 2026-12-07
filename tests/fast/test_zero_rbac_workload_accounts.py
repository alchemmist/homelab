"""Rendered lms/schoolbot/umami identity: dedicated zero-RBAC account, no token mount.

Each of these three releases declared no ServiceAccount, so its Pod ran with the
namespace ``default`` account and whatever token automount that account happens to
have. Nothing in any of the three chart contracts uses the Kubernetes API, so each
release now renders its own bare account and disables automount on the Pod. These
assertions pin the switch and pin the things the switch must not disturb.

CASES maps release name -> (chart dir, extra helm args, workload kind,
workload name). SCHOOLBOT_UID/LMS_GID are the pod security identities
schoolbot pins, repeated in the assertions below rather than compared as
one blob, so a change names itself in the failure.
"""

import subprocess
from pathlib import Path
from typing import Final

import yaml

from ci.quality.closed_root_backend import Obj, entries, plain, view, whole

ROOT = Path(__file__).resolve().parents[2]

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

SCHOOLBOT_UID: Final = 10001
LMS_GID: Final = 10001


def _objects(release: str) -> list[Obj]:
    chart, extra, _, _ = CASES[release]
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            release,
            str(ROOT / chart),
            "--namespace",
            release,
            *extra,
        ],
        text=True,
    )
    return [item for item in yaml.safe_load_all(rendered) if isinstance(item, dict)]


def _name(item: Obj) -> str:
    return plain(view(item["metadata"])["name"])


def _pod_spec(release: str) -> Obj:
    _, _, kind, name = CASES[release]
    workload = next(
        item for item in _objects(release) if item["kind"] == kind and _name(item) == name
    )
    return view(view(view(view(workload["spec"])["template"])["spec"]))


def _container(pod: Obj, index: int = 0) -> Obj:
    return view(entries(pod["containers"])[index])


def _probe_paths(container: Obj) -> list[str]:
    """Return the httpGet path of every probe the container declares, in probe order."""
    return [
        plain(view(view(container[probe])["httpGet"])["path"])
        for probe in ("startupProbe", "readinessProbe", "livenessProbe")
        if probe in container
    ]


def test_each_release_renders_its_own_non_automounting_account() -> None:
    """The account exists, is namespace-pinned, and self-mounts nothing."""
    for release in sorted(CASES):
        accounts = [item for item in _objects(release) if item["kind"] == "ServiceAccount"]
        assert [_name(item) for item in accounts] == [release], release
        account = accounts[0]
        assert plain(view(account["metadata"])["namespace"]) == release, release
        assert account["automountServiceAccountToken"] is False, release


def test_each_pod_names_the_account_and_disables_automount() -> None:
    for release in sorted(CASES):
        pod = _pod_spec(release)
        assert plain(pod["serviceAccountName"]) == release, release
        assert pod["automountServiceAccountToken"] is False, release


def test_no_rbac_objects_in_any_render() -> None:
    """A rendered release must not create Role/RoleBinding/ClusterRole objects."""
    for release in sorted(CASES):
        kinds = {str(item["kind"]) for item in _objects(release)}
        for rbac in ("Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding"):
            assert rbac not in kinds, (release, sorted(kinds))


def test_identity_switch_left_workload_contracts_intact() -> None:
    """Only identity plumbing changed: credentials, mounts, probes, placement.

    Credentials still arrive per-key from the externally owned Secret;
    volume mounts and the pod fsGroup are untouched; the schoolbot
    non-root identity and its three probes stay as they were; umami's
    envFrom on the externally owned Secret, the CA mount and both probes
    stay; and the single-node pin remains the release's only placement
    constraint.
    """
    lms = _pod_spec("lms")
    lms_container = _container(lms)
    refs: set[tuple[str, str]] = set()
    for entry in entries(lms_container["env"]):
        source = view(view(entry).get("valueFrom", {}))
        reference = view(source.get("secretKeyRef", {}))
        if reference:
            refs.add((plain(reference["name"]), plain(reference["key"])))
    assert ("lms-pg-common", "LMS_DATABASE_URL") in refs
    assert ("socrat-authentik-lms", "client-secret") in refs
    assert entries(_container(lms)["volumeMounts"])
    lms_security = view(lms["securityContext"])
    assert whole(lms_security["fsGroup"]) == LMS_GID
    assert plain(lms_security["fsGroupChangePolicy"]) == "OnRootMismatch"
    assert plain(view(view(lms_container["readinessProbe"])["httpGet"])["path"]) == "/healthz"

    schoolbot = _pod_spec("schoolbot")
    schoolbot_container = _container(schoolbot)
    schoolbot_security = view(schoolbot["securityContext"])
    assert schoolbot_security["runAsNonRoot"] is True
    assert whole(schoolbot_security["runAsUser"]) == SCHOOLBOT_UID
    assert _probe_paths(schoolbot_container) == ["/api/health"] * 3
    assert [
        plain(view(mount)["name"]) for mount in entries(schoolbot_container["volumeMounts"])
    ] == ["attachments"]
    assert [
        plain(view(mount)["mountPath"]) for mount in entries(schoolbot_container["volumeMounts"])
    ] == ["/data/attachments"]

    umami = _pod_spec("umami")
    umami_container = _container(umami)
    assert [
        plain(view(view(source)["secretRef"])["name"])
        for source in entries(umami_container["envFrom"])
    ] == ["umami-env"]
    assert [plain(view(mount)["name"]) for mount in entries(umami_container["volumeMounts"])] == [
        "pg-ca"
    ]
    assert _probe_paths(umami_container) == ["/api/heartbeat"] * 2
    assert plain(view(umami["nodeSelector"])["kubernetes.io/hostname"]) == "socrat-5"
