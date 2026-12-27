"""Immutable S3 publication can wait; unsafe writes/auth/conflicts cannot."""

from __future__ import annotations

import copy
import socket
import unittest
from typing import TYPE_CHECKING, cast, override
from unittest.mock import Mock, patch

import pytest
import test_s3_engine as fixture

if TYPE_CHECKING:
    import test_s3_engine

    from services.spi.backend.core import Failure, Store
    from services.spi.backend.s3_evidence import (
        S3Evidence,
        StorageConflict,
        StoragePermanent,
        StorageTransient,
    )
    from services.spi.backend.service import Engine
else:
    from core import Failure, Store
    from s3_evidence import S3Evidence, StorageConflict, StoragePermanent, StorageTransient


class StorageWaitTests(unittest.TestCase):
    """Wait until immutable S3 publication completes; refuse unsafe writes.

    This class only borrows the fixture's setUp
    (`fixture.EngineStorageTests.setUp(self)`), so it never sees the
    attributes that setUp actually builds and mypy reports `attr-defined`
    at every use. `now` is worse: it is rebound inside a test body, which
    scopes it to that method and breaks its siblings. Declaring them
    once, with the types the implementations really use
    (Store/WaitOwners/Engine), replaces ~29 errors with 11 lines.
    """

    now: float
    store: Store
    key: str
    s: Mock
    g: Mock
    engine: Engine
    r: dict[str, object]
    data: dict[str, object]
    deadline: object

    def verify(self, key: str, raw: bytes) -> dict[str, object]:
        """Borrow the fixture's publication verifier for this suite."""
        borrowed = cast("test_s3_engine.EngineStorageTests", self)
        return fixture.EngineStorageTests.verify(borrowed, key, raw)

    @override
    def setUp(self) -> None:
        self.now = 1000.0
        clock = patch("time.time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        fixture.EngineStorageTests.setUp(cast("test_s3_engine.EngineStorageTests", self))
        row = self.store.owners.bind(self.key, "1234", "durable-v1", "publish", self.now)
        with self.store.db() as c:
            c.execute("update workflow_wait_owner set phase='ready' where job_id=?", (self.key,))
        self.data = self.store.owners.envelope(row)
        self.deadline = row["deadline"]

    def test_partial_upload_wait_reuses_binding_and_report_without_model_or_new_claim(
        self,
    ) -> None:
        """A transient upload defers once and reuses the existing binding."""
        calls: list[str] = []
        transient_from_second_attempt = 2

        def upload(k: str, raw: bytes) -> dict[str, object]:
            calls.append(k)
            if len(calls) == transient_from_second_attempt:
                raise StorageTransient(120, reason="DNS_RESOLUTION")
            return self.verify(k, raw)

        self.s.ensure_object.side_effect = upload
        waiting = self.engine.run_v1("publish", self.data)
        assert (waiting["status"], waiting["code"], waiting["stage"]) == (
            "deferred",
            "STORAGE_TRANSIENT",
            "publish",
        )
        assert waiting["deadline"] == self.deadline
        assert waiting["execution_id"] == "1234"
        retained = cast("dict[str, object]", copy.deepcopy(self.store.get(self.key)["result"]))
        publication = cast("dict[str, object]", retained["storage_publication"])
        assert len(cast("list[object]", publication["verified"])) == 1
        assert retained["report"] == self.r["report"]
        self.g.request.assert_not_called()
        assert self.engine.run_v1("publish", self.data) == waiting
        assert len(calls) == transient_from_second_attempt
        self.now = cast("float", waiting["due_at"])
        done = self.engine.run_v1("publish", waiting)
        assert done["status"] == "complete"
        assert calls.count(calls[0]) == 1
        cast("Mock", self.engine.model).analyze.assert_not_called()
        assert self.store.get(self.key)["attempts"] == 1

    def test_permanent_and_conflict_storage_errors_stay_fatal(self) -> None:
        """Permanent and conflict storage failures never enter the wait path."""
        self.s.ensure_object.side_effect = StoragePermanent()
        with pytest.raises(Failure, match="STORAGE_PERMANENT"):
            self.engine.run_v1("publish", self.data)
        cast("Mock", self.engine.model).analyze.assert_not_called()

    def test_conflicting_bytes_stay_fatal(self) -> None:
        """Conflicting stored bytes remain a fatal publication failure."""
        self.s.ensure_object.side_effect = StorageConflict()
        with pytest.raises(Failure, match="STORAGE_CONFLICT"):
            self.engine.run_v1("publish", self.data)
        cast("Mock", self.engine.model).analyze.assert_not_called()

    def test_storage_wait_does_not_extend_absolute_deadline(self) -> None:
        """A transient storage wait can never extend the absolute deadline."""
        self.s.ensure_object.side_effect = StorageTransient()
        self.now = cast("float", self.deadline) - 200
        with self.store.db() as c:
            c.execute(
                "update workflow_wait_owner set expires=? where job_id=?",
                (self.now + 180, self.key),
            )
        with pytest.raises(Failure, match="WAIT_DEADLINE_EXCEEDED"):
            self.engine.run_v1("publish", self.data)

    def test_backend_rejects_storage_defer_outside_publish(self) -> None:
        """The storage backend refuses defers outside the publish stage."""
        row: dict[str, object] = {"stage": "analyze"}
        with pytest.raises(Failure, match="UNSAFE_WAIT_ERROR"):
            self.store.owners.finish(row, deferred=True, now=self.now, code="STORAGE_TRANSIENT")


class StorageReasonTests(unittest.TestCase):
    """Transport failures report closed-set reasons, never raw messages."""

    def test_dns_exception_is_typed_not_raw_message(self) -> None:
        """A DNS failure maps to DNS_RESOLUTION without leaking credentials."""

        def wire(
            _method: str,
            _url: str,
            _headers: dict[str, str],
            _body: bytes,
            _timeout: float,
        ) -> tuple[int, dict[str, str], bytes]:
            msg = "credential-must-not-leak"
            raise socket.gaierror(msg)

        s = S3Evidence("access", "secret", transport=wire)
        with pytest.raises(StorageTransient) as cm:
            s.ensure_object("spi/v1/" + "a" * 64 + "/" + "b" * 64 + "/manifest.json", b"{}")
        assert cm.value.reason == "DNS_RESOLUTION"
        assert "credential" not in str(cm.value)

    def test_http_503_temporary_but_403_not(self) -> None:
        """A 503 is transient, while a 403 stays a permanent failure."""
        key = "spi/v1/" + "a" * 64 + "/" + "b" * 64 + "/manifest.json"
        service_unavailable = 503
        http_forbidden = 403
        for status in (service_unavailable, http_forbidden):

            def transport(
                _method: str,
                _url: str,
                _headers: dict[str, str],
                _body: bytes,
                _timeout: float,
                status: int = status,
            ) -> tuple[int, dict[str, str], bytes]:
                """Serve one fixed HTTP status without touching the payload."""
                return (status, {}, b"")

            s = S3Evidence("access", "secret", transport=transport)
            if status == service_unavailable:
                with pytest.raises(StorageTransient) as cm:
                    s.ensure_object(key, b"{}")
                assert cm.value.reason == "HTTP_5XX"
            else:
                with pytest.raises(StoragePermanent):
                    s.ensure_object(key, b"{}")
