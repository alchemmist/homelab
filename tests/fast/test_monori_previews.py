"""Pin the preview credential and storage network boundaries."""

import runpy
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest
import yaml

from ci.quality.common import command


def test_preview_scope() -> None:
    """Only the API writes; the worker gets the transport key and nothing else."""
    args = ["helm", "template", "monori", "charts/monori", "-n", "monori"]
    assert "monori-bank-preview" not in command(args, timeout=60).stdout
    live = command([*args, "-f", "deploy/monori/values.yaml"], timeout=60).stdout
    assert "MONORI_LOCAL_PREVIEW" not in live
    expected = {
        ("Deployment", "monori-sync", "sync"): {"MONORI_BANK_PREVIEW_KEY": "transport"},
        ("Deployment", "monori-back", "back"): {
            "MONORI_BANK_PREVIEW_KEY": "transport",
            "MONORI_PREVIEW_STORAGE_KEY": "storage",
            "MONORI_PREVIEW_S3_ACCESS": "access",
            "MONORI_PREVIEW_S3_SECRET": "secret",
        },
    }
    for obj in yaml.safe_load_all(live):
        if not obj or obj["kind"] not in {"Deployment", "Job"}:
            continue
        spec = obj["spec"]["template"]["spec"]
        assert "monori-bank-preview" not in str(spec.get("volumes", []))
        for container in [*spec.get("initContainers", []), *spec.get("containers", [])]:
            assert "monori-bank-preview" not in str(container.get("envFrom", []))
            refs = []
            for entry in container.get("env", []):
                ref = entry.get("valueFrom", {}).get("secretKeyRef", {})
                if ref.get("name") == "monori-bank-preview":
                    assert not ref.get("optional", False)
                    refs.append((entry["name"], ref["key"]))
            identity = (obj["kind"], obj["metadata"]["name"], container["name"])
            assert sorted(refs) == sorted(expected.pop(identity, {}).items()), identity
    assert not expected


def test_preview_ingress() -> None:
    """No new access to console or from other Monori pods."""
    args = ["helm", "template", "rustfs", "charts/rustfs", "-n", "rustfs"]
    assert (
        "rustfs-monori-previews" not in command([*args, "--set", "enabled=true"], timeout=60).stdout
    )
    live = command([*args, "-f", "charts/rustfs/values-foundation-live.yaml"], timeout=60).stdout
    policy = next(
        obj
        for obj in yaml.safe_load_all(live)
        if obj and obj["metadata"]["name"] == "rustfs-monori-previews"
    )
    assert policy["spec"] == {
        "podSelector": {"matchLabels": {"app": "rustfs"}},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "monori"}
                        },
                        "podSelector": {"matchLabels": {"app": "monori-back"}},
                    }
                ],
                "ports": [{"port": 9000, "protocol": "TCP"}],
            }
        ],
    }


def test_preview_reader() -> None:
    """Only the original pulls request receives the optional bearer credential."""
    pulls = runpy.run_path("deploy/monori-beta/config/reconcile.py")["github_pulls"]
    transport = MagicMock()
    transport.return_value.__enter__.return_value.read.return_value = b"{}"
    with (
        patch.dict(pulls.__globals__, urlopen=transport),
        patch("pathlib.Path.read_text", side_effect=[FileNotFoundError, "example\n"]),
    ):
        pulls("/1")
        pulls("/1")
    anonymous, authenticated = (call.args[0] for call in transport.call_args_list)
    assert not anonymous.has_header("Authorization")
    assert authenticated.get_header("Authorization") == "Bearer example"
    assert "Authorization" not in authenticated.headers


def test_preview_cleanup_quota() -> None:
    """Anonymous cleanup still requires an individual check and guarded delete."""
    cleanup = runpy.run_path("deploy/monori-beta/config/reconcile.py")["cleanup_previews"]
    services = {f"monori-pr-{i}": {"metadata": {"uid": str(i)}} for i in range(24)}
    kube = MagicMock()
    closed = {
        "state": "closed",
        "merged_at": None,
        "base": {"repo": {"full_name": "alchemmist/monori"}},
    }
    pulls = MagicMock(return_value=closed)
    with (
        patch.dict(cleanup.__globals__, github_pulls=pulls, kube=kube),
        patch("pathlib.Path.is_file", return_value=False),
    ):
        cleanup(services, {"monori-pr-0"})
    number = pulls.call_args.args[0].removeprefix("/")
    assert number != "0"
    kube.assert_called_once_with(
        f"/monori-pr-{number}", "DELETE", {"preconditions": {"uid": number}}
    )


def test_only_cleanup_rate_limits_defer_deletion() -> None:
    """Fail closed on authorization and cluster errors even when GitHub is throttled."""
    check = runpy.run_path("deploy/monori-beta/config/reconcile.py")["cleanup_rate_limited"]
    url = "https://api.github.com/repos/alchemmist/monori/pulls/824"
    headers = Message()
    assert not check(HTTPError(url, 403, "Forbidden", headers, None))
    headers["X-RateLimit-Remaining"] = "0"
    assert check(HTTPError(url, 403, "Exhausted", headers, None))
    assert check(HTTPError(url, 429, "Retry later", headers, None))
    assert not check(HTTPError("https://kubernetes.default.svc/", 403, "Forbidden", headers, None))


def test_preview_capacity_preserves_updates_and_cleanup() -> None:
    """Count new admissions in the same sweep without blocking existing PRs."""
    reconcile = runpy.run_path("deploy/monori-beta/config/reconcile.py")["reconcile"]
    existing = {"metadata": {"name": "monori-pr-1"}}
    head = {"repo": {"full_name": "alchemmist/monori"}, "sha": "a" * 40}
    prs = [{"number": n, "draft": False, "head": head} for n in (2, 3, 1)]
    sync = MagicMock()
    cleanup = MagicMock()
    with patch.dict(
        reconcile.__globals__,
        PREVIEW_CAPACITY=2,
        kube=MagicMock(return_value={"items": [existing]}),
        github_pulls=MagicMock(return_value=prs),
        image=MagicMock(return_value="digest"),
        sync_preview=sync,
        cleanup_previews=cleanup,
    ):
        reconcile()
    assert [call.args[1] for call in sync.call_args_list] == [
        "monori-pr-2",
        "monori-pr-1",
    ]
    cleanup.assert_called_once_with(
        {"monori-pr-1": existing}, {f"monori-pr-{n}" for n in (1, 2, 3)}
    )


def test_preview_cleanup_on_merge_only_after_confirmation() -> None:
    """Merge needs no grace period, but reopened and foreign PRs must survive."""
    cleanup = runpy.run_path("deploy/monori-beta/config/reconcile.py")["cleanup_previews"]
    services = {f"monori-pr-{i}": {"metadata": {"uid": str(i)}} for i in range(1, 7)}
    kube = MagicMock()
    merged = {
        "state": "closed",
        "merged_at": "2099-12-31T23:59:59Z",
        "base": {"repo": {"full_name": "alchemmist/monori"}},
    }
    pulls = MagicMock(
        side_effect=[
            {**merged, "base": None},
            {**merged, "base": {"repo": None}},
            merged,
            {**merged, "state": "open", "merged_at": None},
            {**merged, "base": {"repo": {"full_name": "other/monori"}}},
        ]
    )
    with (
        patch.dict(cleanup.__globals__, github_pulls=pulls, kube=kube),
        patch("pathlib.Path.is_file", return_value=True),
    ):
        cleanup(services, {"monori-pr-4"})
    kube.assert_called_once_with("/monori-pr-3", "DELETE", {"preconditions": {"uid": "3"}})


def test_anonymous_page_budget_retains_unconfirmed_services() -> None:
    """Stop before cleanup if another open page would exceed the sweep budget."""
    module = runpy.run_path("deploy/monori-beta/config/reconcile.py")
    reconcile = module["reconcile"]
    page = [{"number": 1, "draft": True}] * module["GITHUB_PAGE_SIZE"]
    pulls = MagicMock(return_value=page)
    kube = MagicMock(return_value={"items": [{"metadata": {"name": "monori-pr-2"}}]})
    with (
        patch.dict(reconcile.__globals__, github_pulls=pulls, kube=kube),
        patch("pathlib.Path.is_file", return_value=False),
        pytest.raises(RuntimeError, match="Anonymous page budget"),
    ):
        reconcile()
    assert pulls.call_count == module["ANONYMOUS_PAGE_LIMIT"]
    kube.assert_called_once_with()


def test_preview_cleanup_outside_memory_quota() -> None:
    """The quota scope uses the pod deadline, not the Job deadline."""
    root = Path("deploy/monori-beta")
    platform = yaml.safe_load_all((root / "platform.yaml").read_text())
    quota = next(doc for doc in platform if doc["kind"] == "ResourceQuota")
    assert quota["spec"]["scopes"] == ["NotTerminating"]
    objects = yaml.safe_load_all((root / "reconciler.yaml").read_text())
    cron = next(doc for doc in objects if doc["kind"] == "CronJob")
    job = cron["spec"]["jobTemplate"]["spec"]
    assert job["template"]["spec"]["activeDeadlineSeconds"] == job["activeDeadlineSeconds"] > 0
