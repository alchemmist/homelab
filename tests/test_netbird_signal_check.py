"""Tests for the NetBird signal reachability check script."""

import importlib.util
import unittest
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "signal_check", ROOT / "scripts/netbird-signal-check.py"
)
assert spec is not None
assert spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class ProbeState(TypedDict, total=False):
    """Mutable recording of what the fake gRPC channel actually performed."""

    closed: bool
    cancelled: bool
    address: str
    credentials: str
    options: list[tuple[str, object]]
    path: str
    metadata: tuple[tuple[str, str], ...]
    timeout: int
    requests: Iterable[object]


class ProbeTests(unittest.TestCase):
    """Exercise the NetBird signal probe with fake responders."""

    def fake(
        self, *, registered: bool = True, fail: bool = False
    ) -> tuple[SimpleNamespace, ProbeState]:
        """Build a fake grpc module and observable call state."""

        class RPCError(Exception):
            def code(self) -> SimpleNamespace:
                """Report the fake RPC status the probe reads."""
                return SimpleNamespace(name="DEADLINE_EXCEEDED")

        state: ProbeState = {"closed": False, "cancelled": False}

        def cancel() -> None:
            state["cancelled"] = True

        def close() -> None:
            state["closed"] = True

        def metadata() -> "list[tuple[str, str]]":
            """Serve the fake initial metadata, or fail like a cancelled RPC."""
            if fail:
                raise RPCError
            return [("x-wiretrustee-peer-registered", "1")] if registered else []

        call = SimpleNamespace(
            initial_metadata=metadata,
            code=lambda: SimpleNamespace(name="DEADLINE_EXCEEDED"),
            cancel=cancel,
        )

        def invoke(
            requests: Iterable[object],
            metadata: tuple[tuple[str, str], ...],
            timeout: int,
        ) -> object:
            """Record the invocation arguments and hand back the live call handle."""
            state["requests"] = requests
            state["metadata"] = metadata
            state["timeout"] = timeout
            return call

        def stream(path: str) -> object:
            """Record the streamed RPC path and return the bound invoker."""
            state["path"] = path
            return invoke

        channel = SimpleNamespace(stream_stream=stream, close=close)

        def secure(
            address: str,
            credentials: str,
            options: "list[tuple[str, object]]",
        ) -> object:
            """Record the secure channel inputs and return the fake channel."""
            state["address"] = address
            state["credentials"] = credentials
            state["options"] = options
            return channel

        return SimpleNamespace(
            RpcError=RPCError,
            secure_channel=secure,
            ssl_channel_credentials=lambda: "trusted-default-roots",
        ), state

    def test_trusted_tls_header_only_stream_and_cleanup(self) -> None:
        """The probe uses trusted TLS, a header-only stream and cleanup.

        The generator is finally released; it never yields
        request DATA.
        """
        grpc, state = self.fake()
        result = check.probe(check.ENTRANCES[0], grpc_module=grpc)
        assert result["registered_header"]
        assert state["cancelled"]
        assert state["closed"]
        assert state["credentials"] == "trusted-default-roots"
        assert ("grpc.ssl_target_name_override", check.HOST) in state["options"]
        assert state["path"] == "/signalexchange.SignalExchange/ConnectStream"
        assert state["metadata"][0][0] == "x-wiretrustee-peer-id"
        expected_peer_id_length = 44
        assert len(state["metadata"][0][1]) == expected_peer_id_length
        assert list(state["requests"]) == []
        assert "metadata" not in result

    def test_missing_header_and_rpc_error_fail_closed_and_release_stream(self) -> None:
        """Missing headers and RPC errors fail closed with the stream released."""
        for registered, fail in [(False, False), (False, True)]:
            grpc, state = self.fake(registered=registered, fail=fail)
            result = check.probe(check.ENTRANCES[0], grpc_module=grpc)
            assert not result["registered_header"]
            assert result["rpc_code"] == "DEADLINE_EXCEEDED"
            assert state["cancelled"]
            assert state["closed"]

    def test_unreviewed_destination_or_unbounded_deadline_refused(self) -> None:
        """Unreviewed destinations and unbounded deadlines are refused."""
        for address, deadline in [
            ("127.0.0.1", 6),
            (check.ENTRANCES[0], 0),
            (check.ENTRANCES[0], 11),
        ]:
            with pytest.raises(ValueError, match="approved entrance and bounded timeout required"):
                check.probe(address, deadline)
