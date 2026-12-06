# Not scheduled: Not yet scheduled: requires individual dependency/side-effect/platform review; not certified by this CI expansion.
"""Tests for the router API endpoints."""

from __future__ import annotations

import copy
import html
import importlib.util
import io
import ipaddress
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast, override
from unittest.mock import patch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from types import ModuleType

    type Request = Callable[[str, Mapping[str, str] | None], str]
    type Forward = dict[str, str]
    type Forwards = list[Forward]

    class RouterApiModule(Protocol):
        """Typed view of the router client module loaded from disk."""

        FIELDS: tuple[str, ...]
        Router: Callable[[Mapping[str, str], str], RouterClient]
        sys: ModuleType
        time: ModuleType

        def parse_forwards(self, page: str) -> Forwards: ...

        def canonical(self, rows: Sequence[Mapping[str, str]]) -> list[tuple[str, ...]]: ...

        def main(self) -> None: ...

    # The checker reads this declared shape of the client; at runtime the stub
    # subclasses the Router class imported from the module under test.
    class RouterClient:
        """Declared shape of the client class the stub subclasses at runtime.

        Attributes reached through a dynamically loaded module are invisible to the
        checker, so the overridden transport and the inherited reconcile behaviour are
        declared here; the runtime base class stays the shipped `Router`.
        """

        base: str
        cookie: str | None

        def request(self, path: str, data: Mapping[str, str] | None = None) -> str:
            """Send one authenticated router request."""
            ...

        def forwards(self) -> Forwards:
            """Read the live forwarding table through the client transport."""
            ...

        def verify(self, expected: Sequence[Mapping[str, str]]) -> Forwards:
            """Wait until the live table matches the expected state."""
            ...

        def replace(
            self,
            expected_rows: Sequence[Mapping[str, str]],
            old: Mapping[str, str],
            new: Mapping[str, str],
        ) -> Forwards:
            """Swap one forward, rolling back when the readback disagrees."""
            ...


import pytest

# The router stores "any remote client" as the IPv4 wildcard address.
ANY_REMOTE_IP = str(ipaddress.IPv4Address(0))

MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "ansible/roles/home_ingress_ha/files/router_api.py"
)
SPEC = importlib.util.spec_from_file_location("home_ingress_router_api", MODULE_PATH)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
ROUTER = cast("RouterApiModule", MODULE)


def _mapping(value: object) -> dict[str, object]:
    """Narrow decoded router responses to a mapping-shaped view."""
    assert isinstance(value, dict)
    return value


def _forward_list(value: object) -> list[dict[str, str]]:
    """Narrow the reported forwarding table of a decoded CLI response."""
    assert isinstance(value, list)
    rows: list[dict[str, str]] = []
    for row in value:
        assert isinstance(row, dict)
        rows.append({str(key): str(item) for key, item in row.items()})
    return rows


def forward(
    address: str,
    local_port: int | str,
    external_port: int | str,
    protocol: str,
    comment: str,
) -> dict[str, str]:
    """Build one router forwarding row."""
    return dict(
        zip(
            ROUTER.FIELDS,
            [
                address,
                str(local_port),
                protocol,
                ANY_REMOTE_IP,
                str(external_port),
                "Wan2",
                "Enabled",
                comment,
            ],
            strict=True,
        )
    )


def existing_forwards() -> list[dict[str, str]]:
    """Return the forwarding table the router starts with."""
    return [
        forward("192.168.0.23", 80, 80, "TCP", "socrat-http"),
        forward("192.168.0.23", 443, 443, "TCP", "socrat-https"),
        forward("192.168.0.23", 22000, 1145, "TCP", "UPNP_device"),
        forward("192.168.0.23", 22000, 1145, "UDP", "UPNP_device"),
        forward("192.168.0.23", 51830, 51830, "UDP", "wg-socrat-0"),
        forward("192.168.0.24", 51830, 51831, "UDP", "wg-socrat-1"),
        forward("192.168.0.23", 22, 2222, "TCP", "ssh-socrat-0"),
        forward("192.168.0.24", 2222, 2223, "TCP", "ssh-socrat-1"),
        forward("192.168.0.23", 2224, 2224, "TCP", "ssh-socrat-2"),
    ]


if TYPE_CHECKING:
    RouterBase = RouterClient
else:
    RouterBase = ROUTER.Router


class SimulatedRouter(RouterBase):
    """Router stub with canned rows and injectable add-port failures."""

    def __init__(
        self,
        rows: list[dict[str, str]] | None = None,
        fail_add_port: str | None = None,
    ) -> None:
        """Start from the canned forwarding table with optional add failures."""
        self.rows = copy.deepcopy(existing_forwards() if rows is None else rows)
        self.mutations: list[dict[str, str]] = []
        self.fail_add_port = fail_add_port
        self.failed = False

    @override
    def request(self, path: str, data: Mapping[str, str] | None = None) -> str:
        """Serve the canned forwarding table, or apply one fixture mutation."""
        if data is None:
            return self._forwarding_table(path)
        if path != "/boafrm/formPortFw":
            raise AssertionError(path)
        self.mutations.append(copy.deepcopy(dict(data)))
        if "deleteSelPortFw" in data:
            self._delete_selection(data)
        elif data.get("addPortFwFlag") == "1":
            self._add_forward(data)
        else:
            msg = "Unexpected mutation"
            raise AssertionError(msg)
        return "<html>Applied</html>"

    def _forwarding_table(self, path: str) -> str:
        """Render the canned rows as the router forwarding table page."""
        if path != "/portfw.htm":
            raise AssertionError(path)
        rows: list[str] = []
        for index, row in enumerate(self.rows, 1):
            cells = "".join(
                '<td><font size="2">' + html.escape(row[field]) + "</td>" for field in ROUTER.FIELDS
            )
            rows.append("<tr>" + cells + f'<td><input name="select{index}" value="ON"></td></tr>')
        return "<table>" + "".join(rows) + "</table>"

    def _delete_selection(self, data: Mapping[str, str]) -> None:
        """Drop the single row the router selected, addressed by its fresh selector."""
        selectors = [key for key in data if key.startswith("select")]
        if len(selectors) != 1:
            msg = "Deletion must target exactly one row"
            raise AssertionError(msg)
        self.rows.pop(int(selectors[0][len("select") :]) - 1)

    def _add_forward(self, data: Mapping[str, str]) -> None:
        """Add one single-port WAN2 forward, optionally failing the first attempt."""
        if (
            data["externalFromPort"] == self.fail_add_port
            and data["ip"] == "192.168.0.250"
            and not self.failed
        ):
            self.failed = True
            msg = "Simulated target add failure"
            raise OSError(msg)
        if data["WAN2"] != "ON" or data["protocol"] != "1":
            msg = "Unexpected interface or protocol"
            raise AssertionError(msg)
        if data["fromPort"] != data["toPort"] or data["externalFromPort"] != data["externalToPort"]:
            msg = "Port range unexpectedly changed"
            raise AssertionError(msg)
        self.rows.append(
            forward(
                data["ip"],
                data["fromPort"],
                data["externalFromPort"],
                "TCP",
                data["comment"],
            )
        )


def losing_delete(router: SimulatedRouter) -> Request:
    """Wrap the stub so the first delete response is lost after it was applied."""
    request = router.request
    lost = False

    def lose_delete_response(path: str, data: Mapping[str, str] | None = None) -> str:
        nonlocal lost
        response = request(path, data)
        if data and "deleteSelPortFw" in data and not lost:
            lost = True
            msg = "Delete response lost after apply"
            raise OSError(msg)
        return response

    return lose_delete_response


def losing_add(router: SimulatedRouter) -> Request:
    """Wrap the stub so the first add response is lost after it was applied."""
    request = router.request
    lost = False

    def lose_add_response(path: str, data: Mapping[str, str] | None = None) -> str:
        nonlocal lost
        response = request(path, data)
        if data and data.get("addPortFwFlag") == "1" and not lost:
            lost = True
            msg = "Add response lost after apply"
            raise OSError(msg)
        return response

    return lose_add_response


def changed_by_others_after_delete(router: SimulatedRouter) -> Request:
    """Wrap the stub so an unrelated forward appears while a delete response is lost."""
    request = router.request

    def concurrent_change_after_delete(path: str, data: Mapping[str, str] | None = None) -> str:
        response = request(path, data)
        if data and "deleteSelPortFw" in data:
            router.rows.append(forward("192.168.0.50", 9000, 9000, "TCP", "concurrent"))
            msg = "Delete response lost with concurrent change"
            raise OSError(msg)
        return response

    return concurrent_change_after_delete


class RouterApiTests(unittest.TestCase):
    """Exercise the router API against the simulated router."""

    def run_main(self, router: SimulatedRouter, *arguments: str) -> dict[str, object]:
        """Run the CLI and return parsed JSON output."""
        output = io.StringIO()
        with (
            patch.object(ROUTER, "Router", return_value=router),
            patch.object(ROUTER.sys, "argv", ["router_api.py", *arguments]),
            patch.object(ROUTER.sys, "stdin", io.StringIO("{}")),
            patch.object(ROUTER.time, "sleep"),
            redirect_stdout(output),
        ):
            ROUTER.main()
        return _mapping(json.loads(output.getvalue()))

    def apply(self, router: SimulatedRouter) -> dict[str, object]:
        """Run the apply flow for the router."""
        return self.run_main(
            router,
            "--apply",
            "--expected-old",
            "192.168.0.23",
            "--destination",
            "192.168.0.250",
        )

    def test_only_web_forwards_move_and_seven_unrelated_forwards_survive(self) -> None:
        """Only web forwards move and seven unrelated forwards survive."""
        router = SimulatedRouter()
        original = copy.deepcopy(router.rows)
        result = self.apply(router)
        expected = [
            dict(row, ip="192.168.0.250") if row["external_port"] in ("80", "443") else row
            for row in original
        ]
        assert result["changed"]
        assert ROUTER.canonical(router.rows) == ROUTER.canonical(expected)
        expected_row_count = 9
        expected_mutation_count = 4
        assert len(router.rows) == expected_row_count
        assert len(router.mutations) == expected_mutation_count
        assert all("deleteAllPortFw" not in request for request in router.mutations)

    def test_second_add_failure_restores_both_original_web_forwards(self) -> None:
        """Second add failure restores both original web forwards."""
        router = SimulatedRouter(fail_add_port="443")
        original = copy.deepcopy(router.rows)
        with pytest.raises(OSError, match="Simulated target add failure"):
            self.apply(router)
        assert ROUTER.canonical(router.rows) == ROUTER.canonical(original)
        assert router.failed

    def test_concurrent_unrelated_insert_with_shifted_selectors_refuses_mutation(
        self,
    ) -> None:
        """Concurrent unrelated insert with shifted selectors refuses mutation."""
        router = SimulatedRouter()
        expected = router.forwards()
        router.rows.insert(0, forward("192.168.0.50", 9000, 9000, "TCP", "unrelated"))
        current = copy.deepcopy(router.rows)
        with (
            patch.object(ROUTER.time, "sleep"),
            pytest.raises(RuntimeError, match="does not match expected state"),
        ):
            router.replace(expected, expected[0], dict(expected[0], ip="192.168.0.250"))
        assert router.mutations == []
        assert router.rows == current

    def test_reordered_unchanged_table_uses_fresh_selector_instead_of_stale_index(
        self,
    ) -> None:
        """Reordered unchanged table uses fresh selector instead of stale index."""
        router = SimulatedRouter()
        expected = router.forwards()
        router.rows.reverse()
        expected_row_count = len(router.forwards())
        router.replace(expected, expected[0], dict(expected[0], ip="192.168.0.250"))
        assert "select9" in router.mutations[0]
        assert "select1" not in router.mutations[0]
        changed = [row for row in router.rows if row["ip"] == "192.168.0.250"]
        assert [row["external_port"] for row in changed] == ["80"]
        assert len(router.rows) == expected_row_count

    def test_unexpected_https_target_refuses_entire_operation_before_http_change(
        self,
    ) -> None:
        """Unexpected https target refuses entire operation before http change."""
        router = SimulatedRouter()
        router.rows[1]["ip"] = "192.168.0.99"
        with pytest.raises(RuntimeError, match="expected old state: 443"):
            self.apply(router)
        assert router.mutations == []

    def test_already_targeted_router_rejects_stale_expected_old_without_mutation(
        self,
    ) -> None:
        """Already targeted router rejects stale expected old without mutation."""
        router = SimulatedRouter()
        for row in router.rows[:2]:
            row["ip"] = "192.168.0.250"
        with pytest.raises(RuntimeError, match="expected old state: 80"):
            self.apply(router)
        assert router.mutations == []

    def test_read_only_default_never_mutates_router(self) -> None:
        """Read only default never mutates router."""
        router = SimulatedRouter()
        result = self.run_main(router)
        reported = _forward_list(result["forwards"])
        assert ROUTER.canonical(reported) == ROUTER.canonical(existing_forwards())
        assert router.mutations == []

    def test_lost_delete_response_restores_original_after_readback(self) -> None:
        """Lost delete response restores original after readback."""
        router = SimulatedRouter()
        with (
            patch.object(router, "request", side_effect=losing_delete(router)),
            pytest.raises(OSError, match="Delete response lost after apply"),
        ):
            self.apply(router)
        assert ROUTER.canonical(router.rows) == ROUTER.canonical(existing_forwards())
        expected_mutation_count = 2
        assert len(router.mutations) == expected_mutation_count
        assert router.mutations[1]["ip"] == "192.168.0.23"

    def test_lost_add_response_is_verified_without_duplicate_add(self) -> None:
        """Lost add response is verified without duplicate add."""
        router = SimulatedRouter()
        with patch.object(router, "request", side_effect=losing_add(router)):
            result = self.apply(router)
        assert result["changed"]
        expected_row_count = 9
        expected_mutation_count = 4
        assert len(router.mutations) == expected_mutation_count
        assert len(router.rows) == expected_row_count
        moved = [row for row in router.rows if row["ip"] == "192.168.0.250"]
        assert sorted(row["external_port"] for row in moved) == ["443", "80"]

    def test_lost_delete_response_with_unexpected_state_does_not_blindly_restore(
        self,
    ) -> None:
        """Lost delete response with unexpected state does not blindly restore."""
        router = SimulatedRouter()
        with (
            patch.object(
                router,
                "request",
                side_effect=changed_by_others_after_delete(router),
            ),
            pytest.raises(OSError, match="Delete response lost with concurrent change"),
        ):
            self.apply(router)
        unexpected_mutation_count = 1
        assert len(router.mutations) == unexpected_mutation_count
        assert any(row["comment"] == "concurrent" for row in router.rows)
        assert not any(row["external_port"] == "80" for row in router.rows)

    def test_malformed_forward_table_is_rejected(self) -> None:
        """Malformed forward table is rejected."""
        with pytest.raises(ValueError, match="Unexpected router forwarding table format"):
            ROUTER.parse_forwards('<tr><td>192.168.0.23</td><td><input name="select1"></td></tr>')
        with pytest.raises(ValueError, match="Missing router forwarding table"):
            ROUTER.parse_forwards("<html>Login required</html>")


if __name__ == "__main__":
    unittest.main()
