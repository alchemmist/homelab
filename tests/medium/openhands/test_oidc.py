"""Auth gate invariants; no live credentials or IdP writes in these tests."""

import base64
import copy
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast, override

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "openhands_oidc", ROOT / "scripts/provision-openhands-oidc.py"
)
assert spec is not None
m = importlib.util.module_from_spec(spec)
module_loader = spec.loader
assert module_loader is not None
module_loader.exec_module(m)

PLANNED_CREATES = 3


def entries(payload: object) -> list[object]:
    """Narrow an untyped rendered list before indexed access."""
    if not isinstance(payload, list):
        msg = f"expected a manifest list, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def view(payload: object) -> "dict[str, object]":
    """Narrow an untyped rendered manifest before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a manifest mapping, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


class NativeOIDC(unittest.TestCase):
    """Tests for the native OpenHands OIDC configuration."""

    bindings: "list[dict[str, object]]"
    journal: "dict[str, object] | None"

    @override
    def setUp(self) -> None:
        """Load the owner identity and journal fixture."""
        self.owner = {"pk": "owner"}
        self.settings = copy.deepcopy(m.PROVIDER)
        self.provider = {**self.settings, "pk": 1, "client_secret": "fixture-only"}
        self.app = {**m.APP, "pk": "app", "provider": 1}
        self.journal = {
            "status": "active",
            "provider_pk": 1,
            "app_pk": "app",
            "client_secret": "fixture-only",
        }
        self.bindings = [
            {
                "group": "owner",
                "user": None,
                "policy": None,
                "enabled": True,
                "negate": False,
                "failure_result": False,
            }
        ]

    def validate(self) -> None:
        """Run the validator against the scripted API journal."""

        def rows(_path: object) -> "list[dict[str, object]]":
            return list(self.bindings)

        api = SimpleNamespace(rows=rows)
        m.validate(api, self.owner, self.settings, self.provider, self.app, self.journal)

    def test_cookie_secret_uses_go_raw_url_alphabet(self) -> None:
        """Verify the cookie secret uses the Go raw-url alphabet."""
        raw = bytes([251]) * 32
        encoded = m.encode_cookie_secret(raw)
        assert "+" not in encoded
        assert "/" not in encoded
        assert base64.urlsafe_b64decode(encoded) == raw
        with pytest.raises(RuntimeError):
            m.encode_cookie_secret(b"too short")

    def test_owner_only_existing_identity(self) -> None:
        """Verify only the existing owner identity passes validation."""
        self.validate()

    def test_no_adoption_or_rotation(self) -> None:
        """Verify provider keys are neither adopted nor rotated silently."""
        original: dict[str, object] = view(copy.deepcopy(self.journal))
        for value in (
            None,
            {**original, "status": "pending"},
            {**original, "client_secret": "changed"},
        ):
            self.journal = value
            with pytest.raises(RuntimeError):
                self.validate()

    def test_binding_cannot_expand_or_disable(self) -> None:
        """Verify existing bindings cannot be broadened or disabled."""
        for key, value in [
            ("group", "observer"),
            ("user", "someone"),
            ("policy", "permissive"),
            ("enabled", False),
            ("negate", True),
            ("failure_result", True),
        ]:
            original = copy.deepcopy(self.bindings)
            self.bindings[0][key] = value
            with pytest.raises(RuntimeError):
                self.validate()
            self.bindings = original
        for field in ("negate", "failure_result"):
            value = self.bindings[0].pop(field)
            with pytest.raises(RuntimeError, match="Owner-only admission binding drift"):
                self.validate()
            self.bindings[0][field] = value
        self.bindings *= 2
        with pytest.raises(RuntimeError):
            self.validate()

    def test_callback_or_grant_drift_blocked(self) -> None:
        """Verify callback URLs and grant types must not drift."""
        for key, value in [
            ("client_id", "wrong"),
            ("grant_types", ["authorization_code", "password"]),
            ("redirect_uris", [{"matching_mode": "regex", "url": ".*"}]),
        ]:
            old = copy.deepcopy(self.provider)
            self.provider[key] = value
            with pytest.raises(RuntimeError):
                self.validate()
            self.provider = old


def test_read_only_plan_and_stale_approval_stop_before_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Use only a temporary journal directory and a synthetic, read-only API.

    Separate temp directories model separate operator
    invocations.
    """
    calls: list[bool] = []

    def api(path: Path, *, write: bool = False) -> object:
        assert path == tmp_path / "unused"
        assert not write
        calls.append(write)
        return object()

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Plan or stale approval reached credential delivery")

    monkeypatch.setattr(m.iam, "API", api)
    monkeypatch.setattr(m, "inspect", lambda _: ({"pk": "fixture"}, m.PROVIDER, None, None))
    monkeypatch.setattr(m.subprocess, "check_output", forbidden)
    monkeypatch.setattr(m.subprocess, "run", forbidden)
    state = tmp_path / "journal"
    argv = ["fixture", "--credentials", str(tmp_path / "unused"), "--state-dir", str(state)]
    locks = []
    flock = m.fcntl.flock

    def track_lock(fd: int, operation: int) -> None:
        locks.append(fd)
        flock(fd, operation)

    monkeypatch.setattr(m.fcntl, "flock", track_lock)
    original_umask = os.umask(0o077)
    try:
        for extra in ([], ["--apply", "--approve-plan-hash", "stale"]):
            location = state if not extra else tmp_path / "other-journal"
            monkeypatch.setattr(sys, "argv", [*argv[:-1], str(location), *extra])
            if extra:
                with pytest.raises(RuntimeError, match="Exact fresh plan approval required"):
                    m.main()
            else:
                m.main()
                result = json.loads(capsys.readouterr().out)
                assert result["creates"] == PLANNED_CREATES
                assert not result["existing_identities_modified"]
            assert [p.name for p in location.iterdir()] == ["lock"]
    finally:
        os.umask(original_umask)
        for fd in locks:
            os.close(fd)
    assert calls == [False, False]


class OIDCRender(unittest.TestCase):
    """Tests for rendered OIDC helm values."""

    def helm(self, *args: str) -> "subprocess.CompletedProcess[str]":
        """Render the chart with helm template and the extra args."""
        return subprocess.run(
            [
                "helm",
                "template",
                "openhands",
                str(ROOT / "charts/openhands"),
                "-n",
                "openhands",
                "-f",
                str(ROOT / "deploy/openhands/values.yaml"),
                *args,
            ],
            text=True,
            capture_output=True,
            check=False,
        )

    def objects(self) -> list[dict[str, object]]:
        """Return every rendered manifest object."""
        r = self.helm()
        assert r.returncode == 0, r.stderr
        return [view(v) for v in yaml.safe_load_all(r.stdout) if v]

    def test_only_ingress_terminates_at_oidc(self) -> None:
        """Verify only the Ingress terminates TLS at the OIDC proxy."""
        ingresses = [v for v in self.objects() if v["kind"] == "Ingress"]
        assert len(ingresses) == 1
        i = ingresses[0]
        metadata = view(i["metadata"])
        assert metadata["namespace"] == "identity"
        spec = view(i["spec"])
        rule = view(entries(spec["rules"])[0])
        http = view(rule["http"])
        path = view(entries(http["paths"])[0])
        backend = view(path["backend"])
        service = view(backend["service"])
        assert service["name"] == "openhands-oidc"

    def test_tls_is_tracked_not_hidden_by_healthy_proxy(self) -> None:
        """Verify TLS state is tracked, not masked by a healthy proxy."""
        cert = next(v for v in self.objects() if v["kind"] == "Certificate")
        cert_spec = view(cert["spec"])
        assert cert_spec["secretName"] == "openhands-oidc-tls"
        assert cert_spec["dnsNames"] == ["openhands.socrat.alchemmist.xyz"]
        issuer = view(cert_spec["issuerRef"])
        assert issuer["kind"] == "ClusterIssuer"

    def test_backend_only_reachable_from_gateway(self) -> None:
        """Verify the backend is reachable only from the gateway namespace."""
        p = next(
            v
            for v in self.objects()
            if v["kind"] == "NetworkPolicy" and view(v["metadata"])["name"] == "openhands-boundary"
        )
        p_spec = view(p["spec"])
        rule = view(entries(p_spec["ingress"])[0])
        assert rule["from"] == [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "identity"}},
                "podSelector": {"matchLabels": {"app": "openhands-oidc"}},
            }
        ]

    def test_vps_hostnetwork_source_is_exact_and_proxy_only(self) -> None:
        """Verify VPS HostNetwork source is exact and proxies only."""
        p = next(
            v
            for v in self.objects()
            if v["kind"] == "NetworkPolicy" and view(v["metadata"])["name"] == "openhands-oidc"
        )
        p_spec = view(p["spec"])
        rule = view(entries(p_spec["ingress"])[0])
        assert {"ipBlock": {"cidr": "10.42.0.0/32"}} in entries(rule["from"])
        assert rule["ports"] == [{"port": 4180, "protocol": "TCP"}]

    def test_identity_uses_immutable_subject_not_unverified_mail(self) -> None:
        """Verify identity binds to the immutable subject, not the email."""
        d = next(
            v
            for v in self.objects()
            if v["kind"] == "Deployment" and view(v["metadata"])["name"] == "openhands-oidc"
        )
        container = view(entries(self.pod_spec(d)["containers"])[0])
        args = [cast("str", a) for a in entries(container["args"])]
        assert "--oidc-email-claim=sub" in args
        assert "--scope=openid profile groups offline_access" in args
        assert "--allowed-group=homelab-owner" in args
        assert not any(
            "allow-unverified-email" in a or "skip-issuer-verification" in a for a in args
        )

    def test_oidc_not_custom_auth_or_bearer_bypass(self) -> None:
        """Verify the chart uses OIDC, with no custom-auth bypass."""
        d = next(
            v
            for v in self.objects()
            if v["kind"] == "Deployment" and view(v["metadata"])["name"] == "openhands-oidc"
        )
        pod = self.pod_spec(d)
        c = view(entries(pod["containers"])[0])
        assert not pod["automountServiceAccountToken"]
        assert "@sha256:" in cast("str", c["image"])
        args = [cast("str", a) for a in entries(c["args"])]
        for flag in [
            "--provider=oidc",
            "--allowed-group=homelab-owner",
            "--skip-jwt-bearer-tokens=false",
            "--cookie-secure=true",
            "--code-challenge-method=S256",
        ]:
            assert flag in args
        assert not any("insecure" in a or "skip-auth-route" in a for a in args)
        canvas = next(v for v in self.objects() if v["kind"] == "StatefulSet")
        canvas_pod = self.pod_spec(canvas)
        assert "openhands-oidc" not in str(canvas_pod.get("volumes", []))

    def test_refresh_uses_server_side_sessions_with_30_day_lifetime(self) -> None:
        """Verify the proxy and provider use matching 30-day lifetimes."""
        assert m.PROVIDER["refresh_token_validity"] == "days=30"
        d = next(
            v
            for v in self.objects()
            if v["kind"] == "Deployment" and view(v["metadata"])["name"] == "openhands-oidc"
        )
        c = view(entries(self.pod_spec(d)["containers"])[0])
        args = [cast("str", a) for a in entries(c["args"])]
        for flag in [
            "--session-store-type=redis",
            "--cookie-expire=720h",
            "--cookie-refresh=2m",
        ]:
            assert flag in args
        env = view(
            next(x for x in entries(c["env"]) if view(x)["name"] == "OAUTH2_PROXY_REDIS_PASSWORD")
        )
        value_from = view(env["valueFrom"])
        assert view(value_from["secretKeyRef"]) == {
            "name": "openhands-oidc-sessions",
            "key": "password",
        }

    def test_session_cache_is_private_nonpersistent_and_restricted(self) -> None:
        """Verify the session cache is private, non-persistent and restricted."""
        d = next(
            v
            for v in self.objects()
            if v["kind"] == "Deployment"
            and view(v["metadata"])["name"] == "openhands-oidc-sessions"
        )
        pod = self.pod_spec(d)
        c = view(entries(pod["containers"])[0])
        strategy = view(view(d["spec"])["strategy"])
        assert strategy["type"] == "Recreate"
        assert not pod["automountServiceAccountToken"]
        security = view(c["securityContext"])
        assert security["readOnlyRootFilesystem"]
        assert "@sha256:" in cast("str", c["image"])
        assert not any("persistentVolumeClaim" in str(v) for v in entries(pod["volumes"]))
        p = next(
            v
            for v in self.objects()
            if v["kind"] == "NetworkPolicy"
            and view(v["metadata"])["name"] == "openhands-oidc-sessions"
        )
        policy_spec = view(p["spec"])
        assert policy_spec["ingress"] == [
            {
                "from": [{"podSelector": {"matchLabels": {"app": "openhands-oidc"}}}],
                "ports": [{"port": 6379, "protocol": "TCP"}],
            }
        ]
        assert policy_spec["egress"] == []

    def pod_spec(self, manifest: "dict[str, object]") -> "dict[str, object]":
        """Return the pod spec of a workload manifest."""
        template = view(view(manifest["spec"])["template"])
        return view(template["spec"])

    def test_no_unprotected_ingress_or_bootstrap(self) -> None:
        """Verify enabling the ingress or bootstrap never leaves open paths."""
        assert self.helm("--set", "ingress.enabled=true").returncode != 0
        assert self.helm("--set", "oidc.enabled=false").returncode != 0


if __name__ == "__main__":
    unittest.main()
