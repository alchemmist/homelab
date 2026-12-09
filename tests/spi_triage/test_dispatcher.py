"""Tests for the SPI triage dispatcher."""

import pathlib
import sys
import tempfile
import unittest
from typing import override
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "charts/spi-triage/files"))
import pytest
from core import Store
from dispatcher import Dispatcher

DISPATCH_WAKE_GRACE = 30
FIRST_DISPATCH_WAKE = 130
RETRY_DISPATCH_WAKE = 190
FAILURE_DISPATCH_WAKE = 160


class DispatchTests(unittest.TestCase):
    """Tests for SPI dispatch decision logic."""

    @override
    def setUp(self) -> None:
        """Create a scratch dispatcher store."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name + "/queue.sqlite")

    def enqueue(self, key: str = "a") -> dict[str, object]:
        """Enqueue one event and return its key."""
        job: dict[str, object] = self.store.enqueue({"event_key": key, "episode": key})
        return job

    def test_empty_disabled_and_coalescing(self) -> None:
        """Verify empty, disabled, and coalesced dispatch behavior."""
        calls = []
        d = Dispatcher(self.store, "unused", post=lambda: calls.append(1))
        self.enqueue()
        d.tick()
        assert calls == []
        d.enabled = True
        d.tick()
        d.tick()
        assert calls == [1]
        deadline = self.store.dispatch_status()["deadline"]
        assert isinstance(deadline, float)
        assert deadline > 0

    def test_empty(self) -> None:
        """Verify an empty dispatch ticks without work."""
        d = Dispatcher(self.store, "unused", enabled=True, post=lambda: self.fail("network"))
        assert d.tick() is None

    def test_ambiguous_persists_and_ack_race(self) -> None:
        """Verify ambiguous events persist safely across an ack race."""
        self.enqueue()

        def post() -> None:
            assert self.store.claim()["job_id"] == "a"
            raise TimeoutError

        Dispatcher(self.store, "unused", enabled=True, post=post).tick()
        assert self.store.dispatch_status()["attempts"] == 0
        assert self.store.reserve_dispatch()[0] is None

    def test_deadlines_recovery_and_terminal_lease(self) -> None:
        """Verify deadlines, recovery, and terminal lease transitions."""
        self.enqueue()
        self.enqueue("b")
        self.store.claim()
        self.store.save("a", 4, {}, state="dry_run")
        assert self.store.reserve_dispatch()[0] is not None
        assert self.store.claim()["job_id"] == "b"
        assert self.store.recover_on_start() == 1
        assert self.store.reserve_dispatch()[0] is not None

    def test_backoff_restart_and_due_retry(self) -> None:
        """Verify backoff, restart and due retry scheduling."""
        with (
            patch("core.time.time", return_value=100),
            patch("core._RETRY_JITTER.uniform", return_value=1),
        ):
            self.enqueue()
            _token, deadline = self.store.reserve_dispatch()
            assert deadline == FIRST_DISPATCH_WAKE
            reopened = Store(self.store.path)
            reopened_probe_time = FIRST_DISPATCH_WAKE - 1
            assert reopened.reserve_dispatch(reopened_probe_time) == (None, FIRST_DISPATCH_WAKE)
            assert reopened.reserve_dispatch(FIRST_DISPATCH_WAKE)[1] == RETRY_DISPATCH_WAKE
            self.store.claim()
            self.store.fail("a", "INTERNAL_ERROR")
            failure_probe_time = DISPATCH_WAKE_GRACE + 1
            assert self.store.reserve_dispatch(failure_probe_time) == (None, FAILURE_DISPATCH_WAKE)

    def test_expired_processing_lease(self) -> None:
        """Verify an expired processing lease is reclaimed."""
        with patch("core.time.time", return_value=100):
            self.enqueue()
            self.store.claim()
        assert self.store.reserve_dispatch(2079) == (None, 2080)
        assert self.store.reserve_dispatch(2080)[0] is not None


class ServiceSafetyTests(unittest.TestCase):
    """Tests for dispatcher service safety and lease bounds."""

    def test_expired_lease_while_stage_busy(self) -> None:
        """Verify lease expiry is deferred while the stage is busy."""
        from service import Engine

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp + "/queue.sqlite")
            with patch("core.time.time", return_value=100):
                store.enqueue({"event_key": "a", "episode": "a"})
                store.claim()
            engine = Engine(store, None, None, None)
            calls = []
            dispatcher = Dispatcher(
                store, "unused", enabled=True, post=lambda: calls.append(1), busy=engine.lock.locked
            )
            engine.lock.acquire()
            try:
                assert engine.claim() == {"job_id": ""}
                assert dispatcher.tick() is None
                assert calls == []
                assert store.get("a")["attempts"] == 1
            finally:
                engine.lock.release()
            dispatcher.tick()
            assert calls == [1]
            assert engine.claim() == {"job_id": "a"}

    def test_body_validation_and_partial_timeout(self) -> None:
        """Verify webhook body validation and partial-request timeouts."""
        import socket
        from types import SimpleNamespace

        from core import Failure
        from service import read_request_body

        def check(*, raw: bytes, length: str, code: str, shutdown: bool = True) -> None:
            left, right = socket.socketpair()
            try:
                right.sendall(raw)
                if shutdown:
                    right.shutdown(socket.SHUT_WR)
                with left.makefile("rb") as stream:
                    handler = SimpleNamespace(
                        headers={"Content-Length": length},
                        connection=left,
                        rfile=stream,
                    )
                    with pytest.raises(Failure) as caught:
                        read_request_body(handler, timeout=0.03)
                    assert caught.value.code == code
                    assert left.gettimeout() is None
            finally:
                left.close()
                right.close()

        incomplete_body_code = "INCOMPLETE_BODY"
        body_timeout_code = "REQUEST_BODY_TIMEOUT"
        invalid_request_code = "INVALID_REQUEST"
        invalid_size_code = "INVALID_BODY_SIZE"
        check(raw=b"{", length="2", code=incomplete_body_code)
        check(raw=b"{", length="2", code=body_timeout_code, shutdown=False)
        check(raw=b"[]", length="2", code=invalid_request_code)
        check(raw=b"", length="-1", code=invalid_size_code)
        check(raw=b"", length="bad", code=invalid_size_code)


class DispatchTransportTests(unittest.TestCase):
    """Tests for dispatch transport interruption handling."""

    def test_trickling_headers_are_interrupted_without_body_read(self) -> None:
        """Verify trickling-header requests abort without reading bodies.

        The fake parser waits indefinitely for complete
        headers.
        """
        import http.client
        import socket
        import threading

        class Connection:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                self.sock, self.peer = socket.socketpair()
                self.closed = False

            def connect(self) -> None:
                pass

            def request(self, *_args: object, **_kwargs: object) -> None:
                pass

            def getresponse(self) -> None:
                self.sock.recv(1)
                close_reason = "remote end closed without headers"
                raise http.client.RemoteDisconnected(close_reason)

            def close(self) -> None:
                self.closed = True
                self.sock.close()
                self.peer.close()

        connection = Connection()
        real_timer = threading.Timer
        dispatcher = Dispatcher(None, "unused")
        post_method = "_post"
        post = getattr(dispatcher, post_method)
        with (
            patch("dispatcher.http.client.HTTPConnection", return_value=connection),
            patch(
                "dispatcher.threading.Timer",
                side_effect=lambda _seconds, callback: real_timer(0.02, callback),
            ),
            pytest.raises(http.client.RemoteDisconnected),
        ):
            post()
        assert connection.closed


if __name__ == "__main__":
    unittest.main()
