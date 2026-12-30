"""Offline deployment contracts; no credentials, cluster calls or fixture writes."""

import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


class ArgoRefreshTests(unittest.TestCase):
    """Check Argo CD refresh tokens, session length, and native TLS."""

    def test_short_tokens_with_refresh_and_native_tls(self) -> None:
        """Require offline access, a short refresh threshold, and native TLS."""
        stack = tomllib.loads((ROOT / "kosm.toml").read_text())
        assert stack["defaults"]["ingress"] == {"class": "traefik", "issuer": "letsencrypt-http01"}
        assert stack["authentik"]["enabled"]
        assert stack["authentik"]["url"] == "https://auth.socrat.alchemmist.xyz"
        source = (ROOT / "ansible/roles/argocd_oidc/files/configure.py").read_text()
        assert 'required=["openid","profile","email","offline_access"]' in source
        assert '"access_token_validity":"minutes=5","refresh_token_validity":"hours=8"' in source

    def test_monori_observers_only_read_their_own_application(self) -> None:
        """Keep release observer credentials scoped to their own applications."""
        argo = tomllib.loads((ROOT / "kosm.toml").read_text())["argo-cd"]
        assert argo["access"]["default_role"] == "role:unassigned"
        for app in ("monori", "monori-dev", "monori-prestable"):
            observer = f"{app}-observer"
            assert observer in argo["api_accounts"]
            assert [rule for rule in argo["access"]["permissions"] if rule[0] == observer] == [
                [observer, "applications", "get", f"default/{app}", "allow"]
            ]
            assert all(group[0] != observer for group in argo["access"]["groups"])

    def test_backend_certificate_verification_is_enabled(self) -> None:
        """Require the named backend certificate and refuse skipped verification."""
        v = yaml.safe_load((ROOT / "deploy/argocd/server-transport.yaml").read_text())
        assert v["metadata"]["namespace"] == "argocd"
        assert v["metadata"]["labels"]["homelab.alchemmist.xyz/edge-transport"] == "argocd"
        assert v["spec"]["serverName"] == "argocd.socrat.alchemmist.xyz"
        assert not v["spec"]["insecureSkipVerify"]


if __name__ == "__main__":
    unittest.main()
