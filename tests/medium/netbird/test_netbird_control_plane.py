"""Control-plane deploy, bootstrap, and backup guards. Not a live acceptance test."""

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import types
import unittest
from os import environ
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
BLOCKED_EXIT = 2
REFUSED_EXIT = 2
PINNED_REPO = Path(tempfile.gettempdir()) / "netbird-v082-repo"
PINNED_OPENAPI = Path(tempfile.gettempdir()) / "netbird-0.82.0"
LOOPBACK_REFUSALS = (
    "bootstrap requires a local http port-forward"
    "|bootstrap target must be loopback"
    "|public FQDN is not a bootstrap target"
    "|do not pass an API path"
)


def entries(payload: object) -> "list[object]":
    """Narrow an untyped JSON array before iteration."""
    if not isinstance(payload, list):
        msg = f"expected a JSON array, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def view(payload: object) -> "dict[str, object]":
    """Narrow an untyped JSON mapping before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a JSON object, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def _text(value: str | None) -> str:
    """Return the assert-verified non-null captured output stream."""
    assert isinstance(value, str)
    return value


def load(name: str, filename: str) -> types.ModuleType:
    """Load an offline netbird runtime module from the scripts directory."""
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    module_loader = spec.loader
    assert module_loader is not None
    module_loader.exec_module(module)
    return module


nb = load("netbird_pilot", "scripts/netbird-pilot.py")
deploy = load("netbird_deploy", "ansible/scripts/netbird-deploy.py")
bootstrap = load("netbird_bootstrap", "scripts/netbird-bootstrap.py")
backup = load("netbird_backup", "scripts/netbird-backup.py")


def control_inputs() -> dict[str, object]:
    """Build the reviewed control-plane input document."""
    review = dict.fromkeys(nb.REVIEWS, False)
    for key in nb.CONTROL_REVIEWS:
        review[key] = True
    result: dict[str, object] = {
        "schema_version": 1,
        "management_fqdn": "netbird.socrat.alchemmist.xyz",
        "management_node": "test-node",
        "tls_secret_name": "test-tls",
        "ingress_class": "traefik",
        "stun_node_port": 31478,
        "storage_class": "local-path",
        "review": review,
    }
    return result


def cleared_audit() -> dict[str, object]:
    """Build the cleared runtime-audit document used by status tests."""
    audit: dict[str, object] = json.loads((ROOT / "deploy/netbird/runtime-audit.json").read_text())
    audit.update(
        kubectl_api_read=True,
        udp_3478_listening=False,
        traefik_watches_netbird_edge=True,
        traefik_watches_netbird_pilot=False,
        port_forward_cidrs=["203.0.113.10/32"],
    )
    return audit


class ControlPlaneTests(unittest.TestCase):
    """Check the NetBird control-plane deploy tooling in check mode."""

    def test_repo_check_reports_concrete_blockers_without_applying(self) -> None:
        """The repo check reports concrete blockers without applying."""
        result = subprocess.run(
            [sys.executable, str(ROOT / "ansible/scripts/netbird-deploy.py"), "check"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == BLOCKED_EXIT
        assert "BLOCKED" in _text(result.stderr)
        report: dict[str, object] = json.loads(result.stdout)
        assert not report["apply_allowed"]
        assert not report["network_grant_allowed"]
        assert not report["management_ha"]
        assert report["approved_fqdn"] == "netbird.socrat.alchemmist.xyz"
        assert report["pilot_users"] == ["owner", "tim"]
        scope = view(report["scope"])
        assert not scope["netbird_edge_watched"]
        assert not scope["netbird_pilot_watched"]
        assert scope["crd_namespaces"] == ["argocd"]
        joined_blockers = [
            str(item)
            for group in ("apply_blockers", "network_blockers")
            for item in entries(report[group])
        ]
        blockers = "\n".join(joined_blockers)
        assert "is not listening" not in blockers
        assert not report["udp_3478_preexisting"]
        assert not report["udp_3478_required_before_internal_apply"]
        assert not report["internal_apply_allowed"]
        assert not report["edge_apply_allowed"]
        assert "netbird-edge" in blockers
        assert "password" in blockers
        assert "shared private web frontend" in blockers
        assert "10.250.0.2" in blockers
        assert "unresolved" in blockers
        assert "existing-node" in blockers.lower()
        assert "groups claim" in blockers
        assert "/api/setup" in blockers

    def test_chart_candidate_is_not_marked_verified(self) -> None:
        """The chart candidate stays unverified in the repository."""
        chart = yaml.safe_load((ROOT / "charts/traefik-edge/values.yaml").read_text())
        candidates = json.loads((ROOT / "deploy/netbird/candidates.json").read_text())
        assert "netbird-edge" not in chart["watchNamespaces"]
        assert "netbird-pilot" not in chart["watchNamespaces"]
        assert chart["kubernetesCRD"]["namespaces"] == ["argocd"]
        assert not chart["kubernetesCRD"].get("allowCrossNamespace", False)
        assert not candidates["ingress_class"]["verified"]
        assert not candidates["storage_class"]["verified"]
        assert not candidates["management_fqdn"]["dns_tls_verified"]
        assert not candidates["authentik_oidc"]["groups_claim_verified"]
        assert candidates["routers"]["mode"] == "existing-node"
        assert not candidates["routers"]["existing_node_router_mode_reviewed"]
        assert not candidates["routers"]["placement_resolved"]
        assert not candidates["routers"]["new_machines_approved"]
        assert candidates["ingress_class"]["value"] == "traefik"
        assert candidates["storage_class"]["value"] == "local-path"
        assert nb.image("edge_forwarder") == chart["image"]
        assert (ROOT / "deploy/argocd/apps").joinpath("netbird.yaml").exists()

    def test_control_plane_does_not_require_routers_or_grant_resources(self) -> None:
        """The control plane does not require routers or grant resources."""
        inputs = control_inputs()
        nb.validate_control_plane(inputs)
        with pytest.raises(ValueError, match="unexpected/missing input keys"):
            nb.validate(inputs)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "rendered"
            nb.render_control_plane(inputs, out, ["203.0.113.10/32"])
            assert sorted(path.name for path in out.iterdir()) == ["management.yaml"]
            docs = list(yaml.safe_load_all((out / "management.yaml").read_text()))
            deploy.assert_safe_manifests(docs)
            text = (out / "management.yaml").read_text()
            assert "routing-peer" not in text
            assert "192.168.88.10" not in text
            assert "kind: Secret" not in text
            assert "kind: Service" not in text
            assert "kind: Ingress" not in text
            assert "/oauth2/.well-known/openid-configuration" in text

    def test_cleared_audit_cannot_hide_the_unpatched_chart(self) -> None:
        """A cleared audit cannot hide the unpatched chart."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = root / "inputs.json"
            audit = root / "audit.json"
            out = root / "out"
            inputs.write_text(json.dumps(control_inputs()))
            audit.write_text(json.dumps(cleared_audit()))
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "ansible/scripts/netbird-deploy.py"),
                    "plan",
                    "--inputs",
                    str(inputs),
                    "--audit",
                    str(audit),
                    "--out",
                    str(out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == BLOCKED_EXIT
            assert "BLOCKED" in _text(result.stderr)
            assert not out.exists()

    def test_internal_stage_does_not_wait_for_edge_or_a_listening_udp_port(
        self,
    ) -> None:
        """The internal stage does not wait for edge or a listening UDP port."""
        audit = cleared_audit()
        audit.update(
            traefik_watches_netbird_edge=False,
            udp_3478_listening=False,
            port_forward_cidrs=["203.0.113.10/32", "10.42.0.1/32"],
        )
        chart = yaml.safe_load((ROOT / "charts/traefik-edge/values.yaml").read_text())
        candidates = json.loads((ROOT / "deploy/netbird/candidates.json").read_text())
        delta = json.loads((ROOT / "deploy/netbird/traefik-scope-delta.json").read_text())
        status = deploy.report(control_inputs(), candidates, audit, chart, delta)
        assert status["internal_apply_allowed"]
        assert not status["edge_apply_allowed"]
        assert not status["udp_3478_preexisting"]
        assert not any("is not listening" in item for item in status["apply_blockers"])
        for invalid in ({}, {"port_forward_cidrs": "not-an-array"}):
            incomplete = {key: value for key, value in audit.items() if key != "port_forward_cidrs"}
            incomplete.update(invalid)
            result = deploy.report(control_inputs(), candidates, incomplete, chart, delta)
            assert not result["internal_apply_allowed"]
            assert any(
                "port-forward sources required" in item for item in result["internal_blockers"]
            )
        audit["udp_3478_listening"] = True
        blocked = deploy.report(control_inputs(), candidates, audit, chart, delta)
        assert blocked["internal_apply_allowed"]
        assert not blocked["edge_apply_allowed"]
        assert any("preexisting listener" in item for item in blocked["edge_blockers"])

    def test_in_memory_scope_can_clear_only_after_the_watch_exists(self) -> None:
        """An in-memory scope clears only after the watch exists."""
        chart = yaml.safe_load((ROOT / "charts/traefik-edge/values.yaml").read_text())
        candidates = json.loads((ROOT / "deploy/netbird/candidates.json").read_text())
        delta = json.loads((ROOT / "deploy/netbird/traefik-scope-delta.json").read_text())
        blocked = deploy.report(control_inputs(), candidates, cleared_audit(), chart, delta)
        assert not blocked["apply_allowed"]
        chart["watchNamespaces"] = [*list(chart["watchNamespaces"]), "netbird-edge"]
        ready = deploy.report(control_inputs(), candidates, cleared_audit(), chart, delta)
        assert ready["apply_allowed"]
        assert not ready["network_grant_allowed"]
        assert not (ROOT / "charts/traefik-edge/values.yaml").read_text().count("netbird-edge")

    def test_apply_argv_is_explicit_and_rejects_default_context(self) -> None:
        """The apply argv is explicit and rejects the default context."""
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "rendered"
            nb.render_control_plane(control_inputs(), out, ["203.0.113.10/32"])
            manifest = out / "management.yaml"
            argv = deploy.apply_argv(manifest, "lab")
            assert argv[:4] == ["kubectl", "--context", "lab", "apply"]
            assert "argocd" not in argv
            with pytest.raises(ValueError, match="explicit kubectl context required"):
                deploy.apply_argv(manifest, "default")

    def test_auth_modes_match_upstream_startup_rules(self) -> None:
        """Auth modes match the upstream startup rules."""
        secrets = {
            "NB_RELAY_SECRET": "relay-secret-" * 3,
            "NB_COOKIE_KEY": "cookie",
            "NB_STORE_KEY": "store",
        }
        bootstrap_config = nb.server_config(control_inputs(), secrets, "bootstrap")
        auth = bootstrap_config["server"]["auth"]
        assert not auth["localAuthDisabled"]
        assert "owner" not in auth
        assert bootstrap_config["server"]["stunPorts"] == [3478]
        assert bootstrap_config["server"]["authStore"]["file"] == "idp.db"
        assert bootstrap_config["server"]["listenAddress"] == ":80"
        with tempfile.TemporaryDirectory() as directory:
            witness = Path(directory) / "witness.json"
            witness.write_text(json.dumps({"external_connectors": 0}))
            with pytest.raises(ValueError, match="external IdP connector required"):
                nb.witness_ready(witness)
            witness.write_text(json.dumps({"external_connectors": 1, "client_secret": "nope"}))
            with pytest.raises(ValueError, match="witness must contain only"):
                nb.witness_ready(witness)
            witness.write_text(json.dumps({"external_connectors": 1}))
            nb.witness_ready(witness)
            disabled = nb.server_config(control_inputs(), secrets, "idp-only")
            assert disabled["server"]["auth"]["localAuthDisabled"]
            assert "owner" not in disabled["server"]["auth"]

    def test_idp_only_cli_refuses_missing_witness_without_writing(self) -> None:
        """The idp-only CLI refuses a missing witness without writing.

        Full validate is required by runtime-config; the dict built above
        is incomplete for peers, so the complete pilot fixture shape is
        reused. The stub env's NB_COOKIE_KEY literal is replaced with a
        derived base64 value below.
        """
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "inputs.json"
            target = Path(directory) / "config.yaml"
            source.write_text(
                json.dumps(
                    control_inputs()
                    | {
                        "overlay_cidr": "100.100.0.0/24",
                        "authentik_issuer": "https://auth.socrat.alchemmist.xyz/application/o/netbird-pilot/",
                        "oidc_client_id": "pilot",
                        "login_group": "pilot-login",
                        "routing_peers": [],
                        "resources": [],
                        "review": dict.fromkeys(nb.REVIEWS, True),
                    }
                )
            )
            from tests.medium.netbird.test_netbird_pilot import inputs

            source.write_text(json.dumps(inputs()))
            env = {
                **environ,
                "NB_RELAY_SECRET": "relay-secret-" * 3,
                "NB_COOKIE_KEY": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "NB_STORE_KEY": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            }
            import base64

            env["NB_COOKIE_KEY"] = base64.b64encode(b"a" * 32).decode()
            env["NB_STORE_KEY"] = base64.b64encode(b"b" * 32).decode()
            pilot_argv = [
                sys.executable,
                str(ROOT / "scripts/netbird-pilot.py"),
                "runtime-config",
                "--auth-mode",
                "idp-only",
                "--inputs",
                str(source),
                "--out",
                str(target),
            ]
            result = subprocess.run(
                pilot_argv,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == BLOCKED_EXIT
            assert not target.exists()
            assert env["NB_STORE_KEY"] not in _text(result.stdout) + _text(result.stderr)


class BootstrapTests(unittest.TestCase):
    """Verify NetBird bootstrap refuses public origins and PAT auth."""

    def test_public_origin_and_pat_are_refused(self) -> None:
        """Public origins and PAT creation are refused."""
        for origin in [
            "https://netbird.socrat.alchemmist.xyz",
            "http://netbird.socrat.alchemmist.xyz",
            "http://10.250.0.2:80",
            "http://127.0.0.1:8080/api/setup",
        ]:
            with (
                self.subTest(origin=origin),
                pytest.raises(ValueError, match=LOOPBACK_REFUSALS),
            ):
                bootstrap.assert_loopback(origin)
        body = bootstrap.setup_body("owner@example.com", "long-enough", "Owner")
        assert set(body) == {"email", "password", "name"}
        assert "create_pat" not in body

    def test_claim_redacts_token_and_requires_setup(self) -> None:
        """Claim redacts the token and requires setup."""
        calls: list[tuple[str, object]] = []

        def opener(url: str, body: object) -> dict[str, object]:
            calls.append((url, body))
            if url.endswith("/api/instance"):
                return {"setup_required": True}
            return {
                "user_id": "user123",
                "email": "owner@example.com",
                "personal_access_token": "nbp_secret_token",
            }

        result = bootstrap.claim(
            "http://127.0.0.1:18080",
            "owner@example.com",
            "long-enough",
            "Owner",
            opener,
        )
        assert result["user_id"] == "user123"
        assert result["personal_access_token_redacted"]
        assert "nbp_secret_token" not in json.dumps(result)
        assert "long-enough" not in json.dumps(result)
        second_body = view(calls[1][1])
        assert second_body.get("create_pat") is None
        assert "create_pat" not in second_body

        def claimed(_url: str, _body: object) -> dict[str, object]:
            return {"setup_required": False}

        with pytest.raises(ValueError, match="instance is not waiting for setup"):
            bootstrap.claim(
                "http://127.0.0.1:18080",
                "owner@example.com",
                "long-enough",
                "Owner",
                claimed,
            )

    @unittest.skipUnless(
        (PINNED_REPO / "shared/management/http/api/openapi.yml").is_file(),
        "pinned schema not present",
    )
    def test_setup_body_matches_pinned_openapi(self) -> None:
        """The setup body matches the pinned OpenAPI schema."""
        path = PINNED_REPO / "shared/management/http/api/openapi.yml"
        lock = json.loads((ROOT / "deploy/netbird/upstream.lock.json").read_text())
        pinned_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        assert pinned_sha == lock["sources"]["openapi"]["sha256"]
        schema = yaml.safe_load(path.read_text())
        required = schema["components"]["schemas"]["SetupRequest"]["required"]
        body = bootstrap.setup_body("owner@example.com", "long-enough", "Owner")
        assert required == ["email", "password", "name"]
        assert set(body) == set(required)

    @unittest.skipUnless(
        (PINNED_OPENAPI / "shared/management/http/api/openapi.yml").is_file()
        and (PINNED_REPO / "management/server/user.go").is_file(),
        "pinned source not present",
    )
    def test_native_owner_transfer_updates_an_existing_subject(self) -> None:
        """PUT /api/users/{userId} moves owner to a subject without rewriting IDs.

        A personal owner first login creates the account; the Authentik
        subject must already exist because SaveUser refuses
        addIfNotExists, and this test does not perform that login.
        """
        source = (PINNED_REPO / "management/server/user.go").read_text().splitlines()
        owner_transfer = (
            "initiatorUser.Role == types.UserRoleOwner"
            " && initiatorUser.Id != update.Id"
            " && update.Role == types.UserRoleOwner"
        )
        assert owner_transfer in source[914]
        role_transfer = (
            "initiatorUser.Role != types.UserRoleOwner"
            " && oldUser.Role == types.UserRoleOwner"
            " && update.Role != oldUser.Role"
        )
        assert role_transfer in source[969]
        joined = "\n".join(source)
        assert "return am.SaveOrAddUser(ctx, accountID, initiatorUserID, update, false)" in joined
        assert "updatedUser := oldUser.Copy()" in joined
        assert "updatedUser.Role = update.Role" in joined
        assert "updatedUser.Id = update.Id" not in joined
        assert "func (am *DefaultAccountManager) GetOrCreateAccountByUser" in joined
        schema_path = PINNED_OPENAPI / "shared/management/http/api/openapi.yml"
        lock = json.loads((ROOT / "deploy/netbird/upstream.lock.json").read_text())
        pinned_sha = hashlib.sha256(schema_path.read_bytes()).hexdigest()
        assert pinned_sha == lock["sources"]["openapi"]["sha256"]
        schema = yaml.safe_load(schema_path.read_text())
        operation = schema["paths"]["/api/users/{userId}"]["put"]
        assert (
            operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/UserRequest"
        )
        user_request = schema["components"]["schemas"]["UserRequest"]
        assert user_request["required"] == ["role", "auto_groups", "is_blocked"]
        assert "id" not in user_request["properties"]
        assert "false means do not create user" in joined


class BackupTests(unittest.TestCase):
    """Ensure the NetBird backup plan is quiesced and read-only."""

    def test_plan_is_quiesced_readonly_and_does_not_call_kubectl(self) -> None:
        """The backup plan is quiesced, read-only and never calls kubectl.

        Direct module calls must not run kubectl; the launcher is
        captured first because backup.subprocess is the shared Python
        subprocess module.
        """
        image = nb.image("server")
        body = backup.plan("test-node", image)
        assert body["quiesce_required"]
        assert not body["management_ha"]
        assert body["pod"]["spec"]["containers"][0]["volumeMounts"][0]["readOnly"]
        assert "secret" not in json.dumps(body["pod"])
        assert "hostNetwork" not in json.dumps(body["pod"])
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(
                backup.subprocess, "run", side_effect=AssertionError("kubectl called")
            ):
                assert backup.plan("test-node", image)["quiesce_required"]
            out = Path(directory) / "backup"
            result = real_run(
                [
                    sys.executable,
                    str(ROOT / "scripts/netbird-backup.py"),
                    "plan",
                    "--node",
                    "test-node",
                    "--image",
                    image,
                    "--out",
                    str(out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            pod = yaml.safe_load((out / "sqlite-copy-pod.yaml").read_text())
            assert pod["spec"]["containers"][0]["volumeMounts"][0]["readOnly"]
            refused = real_run(
                [
                    sys.executable,
                    str(ROOT / "scripts/netbird-backup.py"),
                    "execute",
                    "--node",
                    "test-node",
                    "--image",
                    image,
                    "--out",
                    str(Path(directory) / "second"),
                    "--confirm",
                    "no",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert refused.returncode == REFUSED_EXIT


class AnsibleGuardTests(unittest.TestCase):
    """Guard the NetBird Ansible role's local check defaults."""

    def test_role_defaults_to_local_check_without_transport_changes(self) -> None:
        """The role defaults to a local check without transport changes."""
        text = "\n".join(
            path.read_text()
            for path in [
                ROOT / "ansible/playbooks/netbird-control-plane.yml",
                ROOT / "ansible/roles/netbird_control_plane/defaults/main.yml",
                ROOT / "ansible/roles/netbird_control_plane/tasks/main.yml",
            ]
        )
        assert "become: false" in text
        assert "netbird_action: check" in text
        assert "become: true" not in text
        assert "wg-quick" not in text
        assert "root-managed Argo CD" in text
        assert "when: netbird_action == 'apply'" not in text
        assert "site.yml" not in (ROOT / "ansible/playbooks/site.yml").read_text()


if __name__ == "__main__":
    unittest.main()
