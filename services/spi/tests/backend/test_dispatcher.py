"""Durable dispatch reservation, lease safety and bounded body parsing.

Reviewed clock anchors for the reservation and backoff arithmetic: a
claim at t=100 owes the first wake at +30, the retry backstop at +90
and the failure retry at +60. An expired processing lease is due again
one full backoff cycle later.
"""

import http.client
import pathlib
import socket
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from typing import cast, override
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "backend"))
import pytest
from core import Failure, Store
from dispatcher import Dispatcher
from service import BodyReaderApi, Engine, read_request_body

CLAIM_NOW = 100
FIRST_WAKE_AT = 130
ENQUEUED_WAKE_ATTEMPTS = 2
RETRY_BACKSTOP_AT = 160
SECOND_CYCLE_WAKE_AT = 190
EXPIRED_NOW = 2079
EXPIRED_WAKE_AT = 2080


class DispatchTests(unittest.TestCase):
    """Cover reservation deadlines, coalescing and lease-bound recovery."""

    store: Store

    @override
    def setUp(self) -> None:
        """Build one throwaway queue store for every dispatch case."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name + "/queue.sqlite")

    def enqueue(self, key: str = "a") -> dict[str, object]:
        """Enqueue one synthetic episode under the given key."""
        return self.store.enqueue({"event_key": key, "episode": key})

    def test_empty_disabled_and_coalescing(self) -> None:
        """A disabled dispatcher stays silent and coalesces repeated ticks."""
        calls: list[int] = []
        d = Dispatcher(self.store, "unused", post=lambda: calls.append(1))
        self.enqueue()
        d.tick()
        assert calls == []
        d.enabled = True
        d.tick()
        d.tick()
        assert calls == [1]
        assert cast("int", self.store.dispatch_status()["deadline"]) > 0

    def test_empty(self) -> None:
        """An empty queue yields no reservation from one tick."""
        d = Dispatcher(self.store, "unused", enabled=True, post=lambda: self.fail("network"))
        assert d.tick() is None

    def test_ambiguous_persists_and_ack_race(self) -> None:
        """An ack lost mid-flight leaves the reservation un-attempted."""
        self.enqueue()

        def post() -> None:
            """Observe the in-flight claim, then drop the acknowledgement."""
            assert self.store.claim()["job_id"] == "a"
            ack_lost = "Ack lost mid-flight"
            raise TimeoutError(ack_lost)

        Dispatcher(self.store, "unused", enabled=True, post=post).tick()
        assert self.store.dispatch_status()["attempts"] == 0
        assert self.store.reserve_dispatch()[0] is None

    def test_webhook_gap_does_not_consume_enqueued_event(self) -> None:
        """Only a claim, not a rejected or accepted wake, consumes the reservation."""

        def unavailable() -> None:
            down = "synthetic webhook unavailable"
            raise OSError(down)

        with patch("core.time.time", return_value=CLAIM_NOW):
            self.enqueue()
            Dispatcher(self.store, "unused", enabled=True, post=unavailable).tick()
        reopened = Store(self.store.path)
        with patch("core.time.time", return_value=FIRST_WAKE_AT):
            Dispatcher(reopened, "unused", enabled=True, post=lambda: None).tick()
            assert reopened.dispatch_status()["attempts"] == ENQUEUED_WAKE_ATTEMPTS
            assert reopened.get("a")["attempts"] == 0
            assert reopened.claim()["job_id"] == "a"
            assert reopened.dispatch_status()["attempts"] == 0
            assert not reopened.claim()["job_id"]

    def test_deadlines_recovery_and_terminal_lease(self) -> None:
        """Start-up recovery re-arms a lapsed wake after a fresh claim."""
        self.enqueue()
        self.enqueue("b")
        self.store.claim()
        self.store.save("a", 4, {}, state="dry_run")
        assert self.store.reserve_dispatch()[0] is not None
        assert self.store.claim()["job_id"] == "b"
        assert self.store.recover_on_start() == 1
        assert self.store.reserve_dispatch()[0] is not None

    def test_backoff_restart_and_due_retry(self) -> None:
        """Reservation deadlines survive restarts and failure retries."""
        with (
            patch("core.time.time", return_value=CLAIM_NOW),
            patch("core.random.uniform", return_value=1),
        ):
            self.enqueue()
            _token, deadline = self.store.reserve_dispatch()
            assert deadline == FIRST_WAKE_AT
            reopened = Store(self.store.path)
            assert reopened.reserve_dispatch(FIRST_WAKE_AT - 1) == (
                None,
                FIRST_WAKE_AT,
            )
            assert reopened.reserve_dispatch(FIRST_WAKE_AT)[1] == SECOND_CYCLE_WAKE_AT
            self.store.claim()
            self.store.fail("a", "INTERNAL_ERROR")
            assert self.store.reserve_dispatch(CLAIM_NOW + 1) == (
                None,
                RETRY_BACKSTOP_AT,
            )

    def test_expired_processing_lease(self) -> None:
        """A wake whose processing lease expired becomes reservable again."""
        with patch("core.time.time", return_value=CLAIM_NOW):
            self.enqueue()
            self.store.claim()
        assert self.store.reserve_dispatch(EXPIRED_NOW) == (None, EXPIRED_WAKE_AT)
        assert self.store.reserve_dispatch(EXPIRED_WAKE_AT)[0] is not None


class ServiceSafetyTests(unittest.TestCase):
    """Cover dispatcher and engine coordination around a busy stage lock."""

    def test_expired_lease_while_stage_busy(self) -> None:
        """A busy engine keeps its claim even when the wake lease expires."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp + "/queue.sqlite")
            with patch("core.time.time", return_value=CLAIM_NOW):
                store.enqueue({"event_key": "a", "episode": "a"})
                store.claim()
            engine = Engine(store, None, None, None)
            calls: list[int] = []
            dispatcher = Dispatcher(
                store,
                "unused",
                enabled=True,
                post=lambda: calls.append(1),
                busy=engine.lock.locked,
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
        """Incomplete, trickling and malformed bodies fail with exact codes."""

        def check(raw: bytes, length: str, code: str, *, shutdown: bool = True) -> None:
            """Feed one raw request body and assert the reviewed refusal code."""
            left, right = socket.socketpair()
            try:
                right.sendall(raw)
                if shutdown:
                    right.shutdown(socket.SHUT_WR)
                with left.makefile("rb") as stream:
                    handler = cast(
                        "BodyReaderApi",
                        SimpleNamespace(
                            headers={"Content-Length": length},
                            connection=left,
                            rfile=stream,
                        ),
                    )
                    with pytest.raises(Failure) as caught:
                        read_request_body(handler, timeout=0.03)
                    assert caught.value.code == code
                    assert left.gettimeout() is None
            finally:
                left.close()
                right.close()

        check(b"{", "2", "INCOMPLETE_BODY")
        check(b"{", "2", "REQUEST_BODY_TIMEOUT", shutdown=False)
        check(b"[]", "2", "INVALID_REQUEST")
        check(b"", "-1", "INVALID_BODY_SIZE")
        check(b"", "bad", "INVALID_BODY_SIZE")


class DispatchTransportTests(unittest.TestCase):
    """Cover the bounded transport watch against a silent header trickle."""

    def test_trickling_headers_are_interrupted_without_body_read(self) -> None:
        """The inactivity watchdog interrupts header waits and closes the socket.

        The default Dispatcher binds its post seam straight to the
        private transport, so the public seam exercises the same
        bounded POST.
        """

        class Connection:
            """Stub transport whose header read blocks forever, then drops."""

            def __init__(self, *_args: object, **_kwargs: object) -> None:
                """Create the paired socket that simulates the silent peer."""
                self.sock: socket.socket
                self.peer: socket.socket
                self.sock, self.peer = socket.socketpair()
                self.closed = False

            def connect(self) -> None:
                """Accept the deferred connection request."""

            def request(self, *_args: object, **_kwargs: object) -> None:
                """Accept any request head without answering it."""

            def getresponse(self) -> None:
                """Simulate a parser waiting indefinitely for complete headers."""
                self.sock.recv(1)
                disconnected = "Silent peer never completed the headers"
                raise http.client.RemoteDisconnected(disconnected)

            def close(self) -> None:
                """Mark the stub closed and release both ends of the pair."""
                self.closed = True
                self.sock.close()
                self.peer.close()

        connection = Connection()
        real_timer = threading.Timer
        dispatcher = Dispatcher(None, "unused")
        with (
            patch("dispatcher.http.client.HTTPConnection", return_value=connection),
            patch(
                "dispatcher.threading.Timer",
                side_effect=lambda _seconds, callback: real_timer(0.02, callback),
            ),
            pytest.raises(http.client.RemoteDisconnected),
        ):
            dispatcher.post()
        assert connection.closed


if __name__ == "__main__":
    unittest.main()
