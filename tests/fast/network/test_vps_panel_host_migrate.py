"""Offline contracts only; no network or real credentials."""

import copy
import importlib.util
import time
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import pytest

spec = importlib.util.spec_from_file_location(
    "host_migrate",
    Path(__file__).resolve().parents[3] / "scripts/vps-panel-host-migrate.py",
)
if spec is None or spec.loader is None:
    failure = "host migrate helper missing for test"
    raise SystemExit(failure)
m: ModuleType = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
OLD, NEW = "1.1.1.1", "8.8.8.8"
STATE_DEFAULT = Path("/", "tmp", "vpn83-20261109-default")
STATE_MIGRATE = Path("/", "tmp", "vpn83-20261109-migrate")
STATE_DENY = Path("/", "tmp", "vpn83-20261109-deny")
STATE_UNNEEDED = Path("/", "tmp", "unneeded")

PAYLOAD_REFUSALS = [
    (
        {"groupId": "../bad", "inboundIds": [1], "hosts": [OLD]},
        "Invalid host group identity",
    ),
    (
        {"groupId": "good", "inboundIds": [1], "hosts": [OLD + ":bad"]},
        "Unexpected host port",
    ),
    (
        {"groupId": "good", "inboundIds": [], "hosts": [OLD]},
        "Unexpected native host DTO",
    ),
    (
        {"groupId": "good", "inboundIds": [1], "hosts": ["11.1.1.1"]},
        "Native group does not contain the approved old address",
    ),
]

HOST_METHOD_REFUSALS = [
    ("GET", "/hosts/update/one", "Unreviewed host API method"),
    ("POST", "/hosts/list", "Unreviewed host API method"),
    ("POST", "/hosts/del/one", "Unreviewed native API operation"),
    ("POST", "/hosts/add", "Unreviewed native API operation"),
    ("POST", "/hosts/update/../bad", "Unreviewed native API operation"),
]


def _mapping(value: object) -> "dict[str, object]":
    """Narrow one decoded native value to its mapping view."""
    assert isinstance(value, dict)
    return value


def _sequence(value: object) -> "list[object]":
    """Narrow one decoded native value to its sequence view."""
    assert isinstance(value, list)
    return value


def _host(value: object) -> "dict[str, object]":
    """Narrow one native host row to its mapping view."""
    assert isinstance(value, dict)
    return value


class HostMigrationTests(unittest.TestCase):
    """Tests for the vps panel host migration offline contracts."""

    def test_only_exact_address_and_its_port_change(self) -> None:
        """Only the approved address (with optional port) is rewritten."""
        group = {
            "groupId": "group-1",
            "inboundIds": [1],
            "hosts": [OLD, OLD + ":443", "11.1.1.1"],
            "remark": "preserve",
            "isDisabled": True,
            "sni": "keep.example",
            "path": "/keep",
        }
        expected = copy.deepcopy(group)
        expected["hosts"] = [NEW, NEW + ":443", "11.1.1.1"]
        assert m.payload(group, OLD, NEW) == expected
        assert _sequence(group["hosts"])[0] == OLD

    def test_bad_group_and_port_refuse_before_network(self) -> None:
        """Malformed identity, DTO, port or address refuses before any network."""
        for group, message in PAYLOAD_REFUSALS:
            with (
                self.subTest(group=group),
                pytest.raises(ValueError, match=r"^" + message + "$"),
            ):
                m.payload(group, OLD, NEW)

    def test_id_binding_credentials_and_retirement_preserved(self) -> None:
        """Host ids, credentials, inbounds and client bindings are preserved."""
        before = {
            "hosts": [
                {"id": 1, "group_id": "one", "address": OLD, "is_disabled": 0},
                {"id": 2, "group_id": "two", "address": OLD, "is_disabled": 1},
            ],
            "inbounds": [{"id": 9, "port": 32063, "enable": 0}],
            "clients": [{"id": 1, "uuid": "sentinel", "quota": 123}],
            "client_inbounds": [{"client_id": 1, "inbound_id": 9}],
        }
        after = m.expected_configuration(before, OLD, NEW, "one")
        hosts = [_host(row) for row in _sequence(after["hosts"])]
        assert hosts[0]["id"] == 1
        assert hosts[0]["address"] == NEW
        assert hosts[1] == _sequence(before["hosts"])[1]
        for key in ("inbounds", "clients", "client_inbounds"):
            assert _mapping(after)[key] == _mapping(before)[key]

    def test_only_known_array_encoding_is_normalized(self) -> None:
        """Only the reviewed array encodings normalize inside the projection."""
        a: dict[str, object] = {
            "hosts": [{"id": 1, "tags": "[]", "snis": None, "path": "/keep", "sni": "keep"}]
        }
        b: dict[str, object] = {
            "hosts": [{"id": 1, "tags": [], "snis": [], "path": "/keep", "sni": "keep"}]
        }
        assert m.canonical_projection(a) == m.canonical_projection(b)
        _host(_sequence(b["hosts"])[0])["path"] = "/changed"
        assert m.canonical_projection(a) != m.canonical_projection(b)

    def test_admin_scope_must_be_explicit_and_bound_to_preview(self) -> None:
        """Admin scope is explicit, and any other scope is refused."""
        assert m.native.NativeSession(STATE_DEFAULT).worker_scope == "node-sync"
        assert m.native.NativeSession(STATE_MIGRATE, worker_scope="admin").worker_scope == "admin"
        with pytest.raises(ValueError, match=r"^Unreviewed worker scope$"):
            m.native.NativeSession(STATE_DENY, worker_scope="unknown")

    def test_host_methods_and_other_mutations_refused(self) -> None:
        """Only the reviewed read/update method pairing reaches the audit."""
        for method, path, message in HOST_METHOD_REFUSALS:
            with (
                self.subTest(path=path),
                pytest.raises(ValueError, match=r"^" + message + "$"),
            ):
                m.native.request("http://127.0.0.1:18082/panel/api", "A" * 48, method, path, {})

    def test_wrong_approval_refuses_session_open(self) -> None:
        """A wrong approval digest refuses the migration before opening it."""
        session = Mock()
        with (
            patch.object(m, "preview", return_value=(session, {}, {"bound": "plan"})),
            pytest.raises(ValueError, match=r"^Fresh approved migration hash required$"),
        ):
            m.apply(STATE_UNNEEDED, OLD, NEW, "wrong")
        session.open.assert_not_called()

    def test_native_null_false_and_current_updated_at_only(self) -> None:
        """A native NULL becomes false and only updated_at moves forward."""
        before: dict[str, object] = {
            "hosts": [
                {
                    "id": 1,
                    "group_id": "g",
                    "address": OLD,
                    "sni_shared_random": None,
                    "updated_at": 0,
                }
            ],
            "clients": [{"uuid": "preserve"}],
        }
        after = copy.deepcopy(before)
        _host(_sequence(after["hosts"])[0]).update(
            address=NEW, sni_shared_random=0, updated_at=int(time.time() * 1000)
        )
        assert m.verify_transition(before, after, OLD, NEW, "g")
        _host(_sequence(after["hosts"])[0])["sni_shared_random"] = 1
        assert not m.verify_transition(before, after, OLD, NEW, "g")
        _host(_sequence(after["hosts"])[0])["sni_shared_random"] = 0
        _host(_sequence(after["hosts"])[0])["updated_at"] = 1
        assert not m.verify_transition(before, after, OLD, NEW, "g")

    def test_single_sni_fallback_native_pool_is_semantically_equal(self) -> None:
        """A single SNI fallback pool equals its encoded native counterpart."""
        a: dict[str, object] = {
            "hosts": [{"sni": "keep.example", "snis": None, "sni_shared_random": None}]
        }
        b: dict[str, object] = {
            "hosts": [
                {
                    "sni": "keep.example",
                    "snis": '["keep.example"]',
                    "sni_shared_random": 0,
                }
            ]
        }
        assert m.canonical_projection(a) == m.canonical_projection(b)
        _host(_sequence(b["hosts"])[0])["snis"] = '["different.example"]'
        assert m.canonical_projection(a) != m.canonical_projection(b)


if __name__ == "__main__":
    unittest.main()
