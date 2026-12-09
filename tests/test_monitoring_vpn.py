"""Tests for the VPN-accessible monitoring setup."""

from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import patch
from urllib.error import URLError

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from types import ModuleType

    type CounterStateFixture = dict[str, dict[str, float]]

    class CollectVpnModule:
        """Typed view of the collector module loaded from disk.

        The tests patch the module's own `subprocess` and `urllib.request` handles,
        so those namespaces are part of the declared shape as well. The
        `write_metrics` and `collect` signatures mirror
        ansible/roles/monitoring_vpn/files/collect_vpn.py, and the call sites in
        this module call the collector with keyword arguments.
        """

        subprocess: ModuleType
        urllib: ModuleType

        def peer_host(self, line: str) -> str | None: ...

        def is_private(self, host: str) -> bool: ...

        def observe_streams(self, ports: Sequence[int]) -> int: ...

        def read_xray_user_counters(self, url: str, timeout: float) -> dict[str, int]: ...

        def read_registered_clients(self, db_path: str) -> int | None: ...

        def active_users(
            self,
            counters: Mapping[str, int],
            state: dict[str, dict[str, float]],
            now: float,
            window: float,
        ) -> list[str]: ...

        def write_metrics(self, *args: object, **kwargs: object) -> None: ...

        def collect(self, **kwargs: object) -> int: ...


SOURCE = Path(__file__).resolve().parents[1] / "ansible/roles/monitoring_vpn/files/collect_vpn.py"
SPEC = importlib.util.spec_from_file_location("collect_vpn", SOURCE)
assert SPEC is not None
assert SPEC.loader is not None
LOADED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LOADED)
MODULE = cast("CollectVpnModule", LOADED)

HTTP_TIMEOUT = 5.0
ACTIVITY_NOW = 1000.0
ESTABLISHED_STREAMS = 5
REGISTERED_CLIENTS = 3
PUBLIC_READABLE_MODE = 0o644
VPN_ENTRYPOINT_PORTS = [32087, 32053, 32083, 32063]
XRAY_METRICS_URL = "http://127.0.0.1:11112/debug/vars"
COLLECTION_TIMEOUT = 5.0
ACTIVITY_WINDOW = 60.0


def counters_payload(users: Mapping[str, Mapping[str, int]]) -> io.BytesIO:
    """Build an xray expvar debug payload for the given per-user counters."""
    body = json.dumps(
        {
            "cmdline": ["xray"],
            "memstats": {},
            "stats": {"user": users},
        }
    ).encode()
    return io.BytesIO(body)


class PeerParsingTests(unittest.TestCase):
    """Verify VPN monitoring parses wg peer endpoint lines."""

    def test_ipv6_mapped_ipv4_peer_is_dotted(self) -> None:
        """IPv6-mapped IPv4 peers resolve to dotted addresses."""
        line = "0 0 [::ffff:109.120.141.60]:32063 [::ffff:91.78.10.210]:51414"
        assert MODULE.peer_host(line) == "91.78.10.210"

    def test_native_ipv4_peer(self) -> None:
        """Native IPv4 peer addresses are extracted."""
        line = "0 0 10.250.0.2:32087 31.173.86.226:25560"
        assert MODULE.peer_host(line) == "31.173.86.226"

    def test_state_prefix_is_tolerated(self) -> None:
        """A leading state prefix is tolerated."""
        line = "ESTAB 0 0 [::ffff:109.120.141.60]:32083 [::ffff:31.173.86.226]:25560"
        assert MODULE.peer_host(line) == "31.173.86.226"

    def test_private_ranges_are_filtered(self) -> None:
        """Private ranges are recognized and filtered."""
        for host in (
            "10.250.0.1",
            "192.168.0.23",
            "127.0.0.1",
            "172.17.0.2",
            "fe80::1",
            "::1",
        ):
            assert MODULE.is_private(host), host
        for host in ("109.173.40.247", "109.120.141.60", "91.78.10.210", "172.32.0.1"):
            assert not MODULE.is_private(host), host


class StreamCountTests(unittest.TestCase):
    """Count active streams from mixed monitoring output.

    The four fixture `ss` lines describe ESTABLISHED_STREAMS (5) established
    streams, split across the VPN entrypoint ports the fixture collector is
    configured with.
    """

    def test_streams_from_mixed_output(self) -> None:
        """Streams from mixed ss output are counted correctly.

        The fixture lines are built so the mixed output exposes exactly
        ESTABLISHED_STREAMS established sessions.
        """
        stdout = (
            "0 0 [::ffff:109.120.141.60]:32063 [::ffff:91.78.10.210]:51414\n"
            "0 0 [::ffff:109.120.141.60]:32063 [::ffff:91.78.10.210]:51415\n"
            "0 0 [::ffff:10.250.0.2]:32083 [::ffff:80.251.125.77]:40001\n"
            "0 0 [::ffff:109.120.141.60]:32053 [::ffff:10.250.0.1]:40002\n"
            "0 0 [::ffff:10.250.0.2]:32087 [::ffff:109.173.40.247]:40003\n"
        )
        result = subprocess.CompletedProcess([], 0, stdout=stdout)
        with patch.object(MODULE.subprocess, "run", return_value=result):
            assert MODULE.observe_streams([32087, 32053, 32083, 32063]) == ESTABLISHED_STREAMS

    def test_no_streams_is_zero(self) -> None:
        """No matching streams yields a zero count."""
        with patch.object(
            MODULE.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=""),
        ):
            assert MODULE.observe_streams([32087]) == 0

    def test_all_ports_are_passed_to_ss_filter(self) -> None:
        """All observed ports are passed to the ss filter."""
        with patch.object(
            MODULE.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=""),
        ) as run:
            MODULE.observe_streams([32087, 32053])
        assert run.call_args[0][0][:6] == [
            "ss",
            "-H",
            "-t",
            "state",
            "established",
            "( sport = :32087 or sport = :32053 )",
        ]


class XrayCountersTests(unittest.TestCase):
    """Sum Xray uplink and downlink counters per user."""

    def test_counters_sums_uplink_and_downlink_per_email(self) -> None:
        """Counters sum uplink and downlink per email."""
        payload = counters_payload(
            {
                "mom": {"downlink": 100, "uplink": 5},
                "tim": {"downlink": 7, "uplink": 50},
            }
        )
        with patch.object(MODULE.urllib.request, "urlopen", return_value=payload) as urlopen:
            counters = MODULE.read_xray_user_counters("http://x/debug/vars", HTTP_TIMEOUT)
        assert counters == {"mom": 105, "tim": 57}
        urlopen.assert_called_once_with("http://x/debug/vars", timeout=HTTP_TIMEOUT)

    def test_malformed_payload_raises(self) -> None:
        """Malformed payload bodies raise an error."""
        for body in (b'{"memstats": {}}', b"[]", b"not json"):
            with (
                patch.object(MODULE.urllib.request, "urlopen", return_value=io.BytesIO(body)),
                pytest.raises((KeyError, TypeError, ValueError)),
            ):
                MODULE.read_xray_user_counters("http://x", HTTP_TIMEOUT)


class ActiveUsersTests(unittest.TestCase):
    """Track per-account activity from xray counter growth.

    Every test pins the collector to the clock reading ACTIVITY_NOW and the
    ACTIVITY_WINDOW of silence after which a client stops counting as active.
    """

    def test_growth_marks_user_active_within_window(self) -> None:
        """Counter growth marks a user active within the window."""
        state: dict[str, dict[str, float]] = {
            "counters": {"mom": 100, "tim": 50},
            "last_active": {"mom": 10.0, "tim": 900.0},
        }
        counters = {"mom": 100, "tim": 75}
        users = MODULE.active_users(counters, state, now=ACTIVITY_NOW, window=60)
        assert users == ["tim"]
        assert state["last_active"]["tim"] == ACTIVITY_NOW
        assert state["counters"] == counters

    def test_silent_user_expires_after_window(self) -> None:
        """A silent user expires after the window."""
        state: CounterStateFixture = {"counters": {"mom": 100}, "last_active": {"mom": 100.0}}
        users = MODULE.active_users({"mom": 100}, state, now=ACTIVITY_NOW, window=60)
        assert users == []

    def test_removed_accounts_are_pruned(self) -> None:
        """Removed accounts are pruned from state."""
        state: dict[str, dict[str, float]] = {
            "counters": {"mom": 100, "gone": 5},
            "last_active": {"mom": 900.0, "gone": 900.0},
        }
        users = MODULE.active_users({"mom": 130}, state, now=ACTIVITY_NOW, window=60)
        assert users == ["mom"]
        assert "gone" not in state["last_active"]
        assert "gone" not in state["counters"]

    def test_counter_reset_after_xray_restart_is_not_activity(self) -> None:
        """A counter reset after restart is not activity."""
        state: CounterStateFixture = {"counters": {"mom": 500}, "last_active": {}}
        users = MODULE.active_users({"mom": 10}, state, now=ACTIVITY_NOW, window=60)
        assert users == []


class CollectorTests(unittest.TestCase):
    """Exercise the monitoring collector across configured ports.

    `collect_run` runs the fixture collector against the VPN entrypoint ports,
    the local xray expvar endpoint and the seconds it may wait for xray before
    failing the collection.
    """

    def collect_run(self) -> int:
        """Run the collector once against the per-test output paths."""
        return MODULE.collect(
            ports=VPN_ENTRYPOINT_PORTS,
            metrics_url=XRAY_METRICS_URL,
            metrics_timeout=COLLECTION_TIMEOUT,
            window=ACTIVITY_WINDOW,
            output=str(self.output),
            state_path=str(self.state),
        )

    @override
    def setUp(self) -> None:
        """Create a temporary output and state path pair."""
        self.directory = tempfile.TemporaryDirectory()
        self.output = Path(self.directory.name) / "vpn.prom"
        self.state = Path(self.directory.name) / "vpn.state.json"

    @override
    def tearDown(self) -> None:
        """Remove the temporary directory."""
        self.directory.cleanup()

    def test_registered_clients_read_from_xui_db(self) -> None:
        """Registered client emails are deduplicated from the x-ui DB.

        The fixture database defines REGISTERED_CLIENTS (3) distinct enabled
        accounts across its inbound documents.
        """
        path = Path(self.directory.name) / "x-ui.db"
        connection = sqlite3.connect(path)
        connection.execute("create table inbounds (settings text)")
        docs = [
            json.dumps(
                {
                    "clients": [
                        {"email": "a@x", "enable": True},
                        {"email": "dup@x", "enable": True},
                    ]
                }
            ),
            json.dumps(
                {
                    "clients": [
                        {"email": "dup@x", "enable": True},
                        {"email": "off@x", "enable": False},
                        {"email": "b@x"},
                    ]
                }
            ),
            "not json",
        ]
        for doc in docs:
            connection.execute("insert into inbounds values (?)", (doc,))
        connection.commit()
        connection.close()
        assert MODULE.read_registered_clients(str(path)) == REGISTERED_CLIENTS
        assert MODULE.read_registered_clients("/nonexistent/nope.db") is None

    def test_registered_clients_metric_exported(self) -> None:
        """The registered clients metric is exported."""
        output = self.directory.name + "/metrics.prom"
        MODULE.write_metrics(output, 3, ["a@x", "b@x"], success=True, registered=7)
        text = Path(output).read_text()
        assert "socrat_vpn_registered_clients 7" in text

    def test_full_success_cycle_across_runs(self) -> None:
        """A full success cycle baselines counters before reporting activity.

        A first sample only records a baseline, so nobody is proven active yet.
        Counter growth keeps the transferring account counting while a new
        account only gets its counters baselined on the sample it appears in;
        on the third run the new account also transfers, and an account that
        never transfers stays unreported across all runs.
        """
        ss = subprocess.CompletedProcess([], 0, stdout="line1\nline2\n")
        payload = counters_payload({"mom": {"downlink": 100, "uplink": 5}})
        with (
            patch.object(MODULE.subprocess, "run", return_value=ss),
            patch.object(MODULE.urllib.request, "urlopen", return_value=payload),
        ):
            assert self.collect_run() == 0
        text = self.output.read_text()
        assert "socrat_vpn_trojan_connections 2" in text
        assert "socrat_vpn_active_clients 0" in text
        assert "socrat_vpn_collection_success 1" in text
        assert self.state.exists()

        payload2 = counters_payload(
            {
                "mom": {"downlink": 220, "uplink": 5},
                "tim": {"downlink": 0, "uplink": 9},
                "tv": {"downlink": 0, "uplink": 0},
            }
        )
        with (
            patch.object(MODULE.subprocess, "run", return_value=ss),
            patch.object(MODULE.urllib.request, "urlopen", return_value=payload2),
        ):
            assert self.collect_run() == 0
        text = self.output.read_text()
        assert "socrat_vpn_active_clients 1" in text
        assert 'socrat_vpn_client_active{email="mom"} 1' in text
        assert 'email="tim"' not in text
        assert 'email="tv"' not in text

        payload3 = counters_payload(
            {
                "mom": {"downlink": 220, "uplink": 5},
                "tim": {"downlink": 0, "uplink": 9},
                "tv": {"downlink": 0, "uplink": 0},
            }
        )
        payload3 = counters_payload(
            {
                "mom": {"downlink": 220, "uplink": 5},
                "tim": {"downlink": 3, "uplink": 9},
                "tv": {"downlink": 0, "uplink": 0},
            }
        )
        with (
            patch.object(MODULE.subprocess, "run", return_value=ss),
            patch.object(MODULE.urllib.request, "urlopen", return_value=payload3),
        ):
            assert self.collect_run() == 0
        text = self.output.read_text()
        assert "socrat_vpn_active_clients 2" in text
        assert 'socrat_vpn_client_active{email="mom"} 1' in text
        assert 'socrat_vpn_client_active{email="tim"} 1' in text
        assert 'email="tv"' not in text
        assert 'email="tv' not in text

    def test_failure_replaces_previous_values_with_failed_collection(self) -> None:
        """Failures replace previous values atomically with no leftovers.

        The published metric file keeps the world-readable PUBLIC_READABLE_MODE
        even after a failed collection.
        """
        with patch.object(
            MODULE.subprocess, "run", side_effect=subprocess.TimeoutExpired("ss", 10)
        ):
            assert self.collect_run() == 1
        text = self.output.read_text()
        assert "socrat_vpn_collection_success 0" in text
        assert "socrat_vpn_trojan_connections 0" in text
        assert "socrat_vpn_active_clients 0" in text
        assert "socrat_vpn_collection_timestamp_seconds 0" in text
        assert self.output.stat().st_mode & 0o777 == PUBLIC_READABLE_MODE
        leftovers = [p.name for p in Path(self.directory.name).iterdir() if p.name.startswith(".")]
        assert sorted(leftovers) == []

    def test_expvar_outage_is_a_failed_collection(self) -> None:
        """An expvar outage is a failed collection."""
        ss = subprocess.CompletedProcess([], 0, stdout="")
        with (
            patch.object(MODULE.subprocess, "run", return_value=ss),
            patch.object(MODULE.urllib.request, "urlopen", side_effect=URLError("down")),
        ):
            assert self.collect_run() == 1
        assert "socrat_vpn_collection_success 0" in self.output.read_text()

    def test_state_corruption_recovered_from_clean_slate(self) -> None:
        """Corrupt state is recovered from a clean slate.

        Fresh state only baselines the counters: the run succeeds, but no
        activity is reported yet.
        """
        self.state.write_text("{ not json")
        ss = subprocess.CompletedProcess([], 0, stdout="")
        payload = counters_payload({"mom": {"downlink": 100, "uplink": 0}})
        with (
            patch.object(MODULE.subprocess, "run", return_value=ss),
            patch.object(MODULE.urllib.request, "urlopen", return_value=payload),
        ):
            assert self.collect_run() == 0
        assert "socrat_vpn_active_clients 0" in self.output.read_text()
        assert "socrat_vpn_collection_success 1" in self.output.read_text()
        assert json.loads(self.state.read_text())["counters"] == {"mom": 100}

    def test_collector_interval_is_five_seconds(self) -> None:
        """The collector interval defaults to five seconds."""
        from pathlib import Path

        path = (
            Path(__file__).resolve().parent.parent
            / "ansible/roles/monitoring_vpn/defaults/main.yml"
        )
        assert "monitoring_vpn_interval: 5s" in path.read_text()


if __name__ == "__main__":
    unittest.main()


class FallbackMetricTests(unittest.TestCase):
    """Verify the fallback latch exports even when collection fails."""

    def test_fallback_latch_is_exported_even_when_collection_fails(self) -> None:
        """The fallback latch exports even when collection fails."""
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "active"
            output = Path(directory) / "vpn.prom"
            for active in (False, True):
                if active:
                    marker.touch()
                MODULE.write_metrics(str(output), 0, [], success=False, fallback_marker=str(marker))
                assert f"socrat_vpn_fallback_active {int(active)}\n" in output.read_text()
