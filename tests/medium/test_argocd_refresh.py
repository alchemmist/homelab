"""Offline deployment contracts; no credentials, cluster calls or fixture writes."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


class ArgoRefreshTests(unittest.TestCase):
    """Check Argo CD refresh tokens, session length, and native TLS."""

    def test_short_tokens_with_refresh_and_native_tls(self) -> None:
        """Require offline access, a short refresh threshold, and native TLS."""
        v = yaml.safe_load((ROOT / "deploy/argocd/values.yaml").read_text())
        oidc = yaml.safe_load(v["configs"]["cm"]["oidc.config"])
        assert "offline_access" in oidc["requestedScopes"]
        assert oidc["refreshTokenThreshold"] == "60s"
        assert v["configs"]["cm"]["users.session.duration"] == "8h"
        assert not v["configs"]["params"]["server.insecure"]
        a = v["server"]["service"]["annotations"]
        assert a["traefik.ingress.kubernetes.io/service.serversscheme"] == "https"
        assert (
            a["traefik.ingress.kubernetes.io/service.serverstransport"]
            == "argocd-argocd-verified-tls@kubernetescrd"
        )
        source = (ROOT / "ansible/roles/argocd_oidc/files/configure.py").read_text()
        assert 'required=["openid","profile","email","offline_access"]' in source
        assert '"access_token_validity":"minutes=5","refresh_token_validity":"hours=8"' in source

    def test_live_gitops_and_bootstrap_values_cannot_drift(self) -> None:
        """Require live GitOps values to match the bootstrap chart and transport."""
        bootstrap = yaml.safe_load((ROOT / "deploy/argocd/values.yaml").read_text())
        live = yaml.safe_load((ROOT / "deploy/platform/argo-cd/values.yaml").read_text())
        assert live == bootstrap
        transport = yaml.safe_load((ROOT / "deploy/argocd/server-transport.yaml").read_text())
        assert live["extraObjects"] == [transport]
        app = yaml.safe_load((ROOT / "deploy/argocd/apps/argo-cd.yaml").read_text())
        assert app["spec"]["sources"][0]["helm"]["valueFiles"] == [
            "$values/deploy/platform/argo-cd/values.yaml",
        ]

    def test_monori_observers_only_read_their_own_application(self) -> None:
        """No cross-stage read, sync, login or inherited role for a release observer."""
        values = yaml.safe_load((ROOT / "deploy/platform/argo-cd/values.yaml").read_text())
        configs = values["configs"]
        assert configs["rbac"]["policy.default"] == "role:unassigned"
        rules = configs["rbac"]["policy.csv"].splitlines()
        for app in ("monori", "monori-dev", "monori-prestable"):
            observer = f"{app}-observer"
            assert configs["cm"][f"accounts.{observer}"] == "apiKey"
            assert [rule for rule in rules if observer in rule] == [
                f"p, {observer}, applications, get, default/{app}, allow",
            ]

    def test_backend_certificate_verification_is_enabled(self) -> None:
        """Require the named backend certificate and refuse skipped verification."""
        v = yaml.safe_load((ROOT / "deploy/argocd/server-transport.yaml").read_text())
        assert v["metadata"]["namespace"] == "argocd"
        assert v["metadata"]["labels"]["homelab.alchemmist.xyz/edge-transport"] == "argocd"
        assert v["spec"]["serverName"] == "argocd.socrat.alchemmist.xyz"
        assert not v["spec"]["insecureSkipVerify"]


if __name__ == "__main__":
    unittest.main()
