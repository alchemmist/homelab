"""Tests for the NetBird internal network resources."""

import importlib.util
import types
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load(name: str, path: str) -> types.ModuleType:
    """Load an offline netbird runtime module by repository path."""
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


net = load("internal_net", "scripts/netbird-internal-network.py")
owner = load("owner_guard", "scripts/netbird-owner-handover.py")
oidc = load("net_oidc", "ansible/roles/identity_integrations/files/netbird_oidc.py")


class InternalNetworkTests(unittest.TestCase):
    """Validate the internal network's exact resources and gateways."""

    def test_single_gateway_exact_resources_and_separate_local_input_gate(self) -> None:
        """A single gateway serves exact resources behind a separate input gate."""
        expected = {"10.250.0.1/32", "10.250.0.2/32", "10.250.0.3/32", "10.250.0.5/32"}
        actual = {a for _, addresses in net.NETWORKS.values() for a in addresses}
        assert actual == expected
        assert set(net.NETWORKS) == {"socrat-0"}
        with pytest.raises(ValueError, match="native admin INPUT"):
            net.resource_body("socrat-0", "10.250.0.1/32")
        assert (
            net.resource_body("socrat-0", "10.250.0.1/32", local_input_authorized=True)["name"]
            == "wg-socrat-0"
        )
        with pytest.raises(ValueError, match="/32 destinations allowed"):
            net.resource_body("socrat-2", "10.250.0.2/32")
        rule = net.gateway_input_policy("real-admin-jwt", "exact-gateway-api")["rules"][0]
        assert rule["sources"] == ["real-admin-jwt"]
        assert rule["destinations"] == ["exact-gateway-api"]
        assert not rule["bidirectional"]
        assert "destinationResource" not in rule
        for address in ["0.0.0.0/0", "10.250.0.0/24", "10.42.0.0/16", "192.168.0.0/24"]:
            with pytest.raises(ValueError, match="/32 destinations allowed"):
                net.resource_body("socrat-0", address)

    def test_clients_do_not_import_routes_but_serve_explicit_networks(self) -> None:
        """Clients import no routes but serve the explicit networks."""
        docs = net.peers()
        assert [o["metadata"]["name"] for o in docs if o["kind"] == "Deployment"] == [
            "machine-socrat-0"
        ]
        for obj in docs:
            if obj["kind"] != "Deployment":
                continue
            assert obj["spec"]["replicas"] == 0
            pod = obj["spec"]["template"]["spec"]
            assert pod["hostNetwork"]
            assert not pod["automountServiceAccountToken"]
            container = pod["containers"][0]
            assert container["resources"]["limits"]["memory"] == "96Mi"
            env = {e["name"]: e.get("value") for e in container["env"]}
            for flag in ["NB_DISABLE_CLIENT_ROUTES", "NB_DISABLE_DNS"]:
                assert env[flag] == "true"
            assert env["NB_DISABLE_SERVER_ROUTES"] == "false"
            assert env["NB_ALLOW_SERVER_SSH"] == "false"
        assert net.router_body("exact-peer")["masquerade"]

    def test_fake_api_admin_group_or_observer_group_never_accepted(self) -> None:
        """Fake API or observer groups never satisfy the admin check."""
        for groups in [
            [],
            [{"name": net.ADMIN_GROUP, "issued": "api", "id": "fake"}],
            [{"name": "netbird-pilot-login", "issued": "jwt", "id": "observer"}],
        ]:
            with pytest.raises(ValueError, match="personally refreshed OIDC admin JWT"):
                net.genuine_admin_group(groups)
        assert (
            net.genuine_admin_group([{"name": net.ADMIN_GROUP, "issued": "jwt", "id": "real"}])
            == "real"
        )
        rule = net.policy_body("real", "resource")["rules"][0]
        assert rule["sources"] == ["real"]
        assert rule["destinationResource"] == {"id": "resource", "type": "host"}
        assert not rule["bidirectional"]
        assert "All" not in str(rule)

    def test_admin_claim_not_part_of_automatic_pilot_human_grants(self) -> None:
        """The admin claim is never granted automatically to pilot humans."""
        assert net.ADMIN_GROUP not in oidc.GROUP_NAMES
        assert net.ADMIN_GROUP in oidc.PROFILE_GROUP_NAMES
        assert net.ADMIN_GROUP in oidc.profile_expression()

    def test_owner_handover_accepts_only_one_exact_owner_device_explicitly(
        self,
    ) -> None:
        """Owner handover accepts only one exact owner device, explicitly."""
        p = {
            "id": "mac",
            "user_id": owner.subject(),
            "approval_required": False,
            "login_expired": False,
        }

        def api(
            peers: "Sequence[object]", policies: "Sequence[object] | None" = None
        ) -> "Callable[[str], list[object]]":
            def route(endpoint: str) -> "list[object]":
                if endpoint == "peers":
                    return list(peers)
                if endpoint == "policies":
                    return list(policies) if policies is not None else []
                return []

            return route

        with pytest.raises(ValueError, match="exact-owner approved personal device"):
            owner.network_snapshot(api([p]))
        assert owner.network_snapshot(api([p]), allow_owner_device=True)[0]["id"] == "mac"
        for peers in [
            [p, p],
            [dict(p, user_id="someone-else")],
            [dict(p, approval_required=True)],
            [dict(p, login_expired=True)],
        ]:
            with pytest.raises(ValueError, match="exact-owner approved personal device"):
                owner.network_snapshot(api(peers), allow_owner_device=True)
        with pytest.raises(ValueError, match="unexpected network grants"):
            owner.network_snapshot(api([p], ["unexpected-policy"]), allow_owner_device=True)
