"""Offline n8n OIDC identity: catalog, ordinary issuer DNS, provisioning rails."""

import hashlib
import importlib.util
import json
import runpy
import subprocess
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
IMG = "harbor.socrat.alchemmist.xyz/n8n/n8n@"
SS = "socrat-n8n"


spec = importlib.util.spec_from_file_location("iam_n8n", ROOT / "scripts/spi-queue-oidc.py")
assert spec is not None
assert spec.loader is not None
iam_n8n = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iam_n8n)


def render() -> dict[tuple[str, str], dict[str, object]]:
    raw = subprocess.check_output(
        [
            "helm",
            "template",
            "n8n",
            str(ROOT / "charts/n8n"),
            "-f",
            str(ROOT / "charts/n8n/values.yaml"),
        ],
        text=True,
    )
    return {(x["kind"], x["metadata"]["name"]): x for x in yaml.safe_load_all(raw) if x}


class N8nOidcCatalogTests(unittest.TestCase):
    """The identity catalog owns the n8n native-oidc admission decision."""

    def test_catalog_is_ready_and_native(self) -> None:
        catalog = json.loads((ROOT / "deploy/identity/services.json").read_text())
        n8n = catalog["n8n"]
        assert n8n["managedBy"] == "native-n8n"
        assert n8n["accessManagement"]["state"] == "ready"
        assert "no JIT" in n8n["accessManagement"]["reason"]
        assert n8n["admission"] == "native-oidc"
        assert n8n["redirect"] == ("https://n8n.socrat.alchemmist.xyz/rest/sso/oidc/callback")
        assert n8n["groups"] == ["homelab-owner", "app-n8n-user"]


def _pod_spec() -> dict[str, object]:
    """Return the rendered n8n Deployment pod spec."""
    n8n = render()["Deployment", "n8n"]
    template = cast("dict[str, object]", cast("dict[str, object]", n8n["spec"])["template"])
    return cast("dict[str, object]", template["spec"])


def _container_list() -> list[dict[str, object]]:
    """Return the rendered n8n container list."""
    return cast("list[dict[str, object]]", _pod_spec()["containers"])


class N8nOidcChartTests(unittest.TestCase):
    """The chart uses ordinary issuer DNS and carries no dead OIDC env."""

    def test_issuer_uses_system_dns(self) -> None:
        pod = _pod_spec()
        assert "hostAliases" not in pod
        assert "dnsConfig" not in pod
        assert pod.get("dnsPolicy", "ClusterFirst") == "ClusterFirst"

    def test_no_dead_oidc_env(self) -> None:
        env = cast("list[dict[str, object]]", _container_list()[0]["env"])
        assert not [e for e in env if "N8N_SSO_OIDC" in cast("str", e["name"])]

    def test_role_sync_on_main(self) -> None:
        env = cast("list[dict[str, object]]", _container_list()[0]["env"])
        assert {"name": "N8N_SSO_SCOPES_PROVISION_INSTANCE_ROLE", "value": "true"} in env

    def test_image_is_fork_digest(self) -> None:
        image = cast("str", _container_list()[0]["image"])
        assert image.startswith(IMG)


def _script(name: str) -> str:
    return (ROOT / ("scripts/" + name)).read_text()


@pytest.mark.parametrize(
    "name",
    [
        "provision-n8n-oidc.py",
        "activate-n8n-oidc.py",
    ],
)
def test_scripts_share_the_iam_rails(name: str) -> None:
    """Both n8n identity scripts keep the plan/backup/privacy rails visible.

    Credentials are never printed: reporting is digest/hash
    only.
    """
    text = _script(name)
    assert "client_secret" in text
    assert "sha256" in text
    assert "print" in text
    assert "kubectl" in text


def test_provisioner_needs_hash_and_backup() -> None:
    text = _script("provision-n8n-oidc.py")
    assert "--approve-plan-hash" in text
    assert "--backup-receipt" in text
    assert "plan_hash" in text
    assert "uncertain" in text
    assert "no adoption/reset" in text
    assert SS in text


def test_activation_is_single_shot_and_private() -> None:
    """Require the activation script to refuse a second apply and run one transaction."""
    text = _script("activate-n8n-oidc.py")
    assert "features.oidc" in text
    assert "userManagement.authenticationMethod" in text
    assert "already present" in text
    assert "os.umask(0o077)" in text
    assert "BEGIN;" in text
    assert "COMMIT;" in text
    assert "private(" in text


def test_docs_require_ordinary_verified_issuer_dns() -> None:
    doc = (ROOT / "docs/auth/authentik/integrations/n8n-oidc.md").read_text()
    assert "ordinary DNS and verified TLS" in doc
    assert "features.oidc" in doc
    assert "N8N_SSO_OIDC_" in doc


def test_provisioner_module_uses_shared_iam() -> None:
    assert hasattr(iam_n8n, "API")
    assert iam_n8n.FLOWS["authentication_flow"] == "default-authentication-flow"


def test_password_handler_guard_does_not_depend_on_edge_crd_discovery() -> None:
    """The native guard must be installed even where the edge cannot watch this CRD."""
    docs = render()
    pod = _pod_spec()
    (init,) = [
        c
        for c in cast("list[dict[str, object]]", pod["initContainers"])
        if c["name"] == "oidc-only-login"
    ]
    (main,) = [c for c in cast("list[dict[str, object]]", pod["containers"]) if c["name"] == "n8n"]
    assert init["image"] == main["image"]
    args = cast("list[str]", init["args"])
    assert "throw new forbidden_error_1.ForbiddenError('Use Authentik OIDC')" in args[0]
    mounts = cast("list[dict[str, object]]", init["volumeMounts"])
    main_mounts = cast("list[dict[str, object]]", main["volumeMounts"])
    assert {"name": "login-guard", "mountPath": "/guard"} in mounts
    assert {
        "name": "login-guard",
        "mountPath": "/usr/local/lib/node_modules/n8n/dist/controllers/auth.controller.js",
        "subPath": "auth.controller.js",
        "readOnly": True,
    } in main_mounts
    (deny,) = cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", docs["IngressRoute", "n8n-deny-password-login"]["spec"])[
            "routes"
        ],
    )
    assert deny["match"] == (
        "Host(`n8n.socrat.alchemmist.xyz`) && Method(`POST`) && "
        "PathRegexp(`(?i)^/(rest/login|webhook(-test)?/boardgames-covers)/?$`)"
    )
    assert deny["services"] == [{"kind": "TraefikService", "name": "noop@internal"}]


@pytest.mark.parametrize("fault", ["none", "stale", "future", "digest", "mode"])
def test_private_backup_receipt_is_verified_offline(tmp_path: Path, fault: str) -> None:
    """Require private files, matching bytes and a recent nonfuture observation."""
    provision = runpy.run_path(str(ROOT / "scripts/provision-n8n-oidc.py"))
    backup = tmp_path / "synthetic-backup"
    backup.write_bytes(b"offline fixture")
    backup.chmod(0o644 if fault == "mode" else 0o600)
    age = {"stale": provision["BACKUP_MAX_AGE_SECONDS"] + 1, "future": -60}.get(fault, 1)
    observed = datetime.now(UTC) - timedelta(seconds=age)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(
        json.dumps(
            {
                "encryptedBackup": str(backup),
                "observedAt": observed.isoformat(),
                "sha256": "wrong"
                if fault == "digest"
                else hashlib.sha256(backup.read_bytes()).hexdigest(),
            }
        )
    )
    receipt.chmod(0o600)
    if fault == "none":
        provision["verify_backup"](receipt)
    else:
        reason = "Private regular" if fault == "mode" else "Fresh valid encrypted backup"
        with pytest.raises(RuntimeError, match=reason):
            provision["verify_backup"](receipt)
