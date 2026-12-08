"""Offline contract tests for the SPI triage Telegram link outbox.

OUTAGE_RECOVERY_AT is when the two-minute outage recovers on
the fake clock; the promoted publication and the lost-ack
replay both use PROMOTED_REVISION.
"""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import cast, override

import pytest

FILES: Path = Path(__file__).resolve().parents[2] / "backend"

OUTAGE_RECOVERY_AT = 1120
OUTAGE_RETRY_SPAN = 1300
PROMOTED_REVISION = 2
RETRY_REQUEST_COUNT = 2


def load(name: str) -> ModuleType:
    """Load one backend module by file location for the offline fixture."""
    spec = importlib.util.spec_from_file_location(name, FILES / (name + ".py"))
    if spec is None:
        msg = name + " is not an importable module file"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    if spec.loader is None:
        msg = name + " has no importer"
        raise RuntimeError(msg)
    spec.loader.exec_module(module)
    return module


core, links = load("core"), load("telegram_links")


class OutboxTest(unittest.TestCase):
    """Link outbox durability, revisions and guarded retry contracts."""

    @override
    def setUp(self) -> None:
        """Seed one fresh durable card store with a scripted HTTP transport."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = core.Store(Path(self.tmp.name) / "db")
        self.now = 1000
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self.item: dict[str, object] = {
            "link_protocol": 1,
            "episode": "e",
            "generation": 1,
            "copies": [
                {
                    "chat_id": 1,
                    "message_id": 2,
                    "delivery_state": "applied",
                    "applied_revision": 1,
                    "applied_url": "https://github.com/alchemmist/homelab/issues/42#issuecomment-7",
                }
            ],
        }
        self.status = 200
        self.outbox = links.Links(
            self.store, self.http, clock=lambda: self.now, guarded_protocol=True
        )

    def http(
        self,
        method: str,
        path: str,
        **kwargs: object,
    ) -> tuple[int, object]:
        """Record every bounded transport call and replay the fixture card."""
        self.calls.append((method, path, kwargs))
        return self.status, self.item if method == "GET" else {
            "key": "Alert/pod/ns/name",
            "updated": [{"chat_id": 1, "message_id": 2}],
            "pending": [],
        }

    def publication(self, **changes: object) -> dict[str, object]:
        """Return the reviewed primary publication fixture with overrides."""
        base: dict[str, object] = {
            "kind": "comment",
            "role": "primary",
            "issue_number": 42,
            "id": 7,
            "html_url": "https://github.com/alchemmist/homelab/issues/42#issuecomment-7",
        }
        return {**base, **changes}

    def enqueue(self) -> None:
        """Record the primary publication of the episode."""
        self.outbox.record_primary_publication("event", "e", 1, self.publication())

    def receipt(self) -> None:
        """Record the immutable card receipt for the episode."""
        self.outbox.record_card_receipt(
            "e",
            {
                "key": "Alert/pod/ns/name",
                "episode": "e",
                "immutable_key": True,
                "copies": [{"chat_id": 1, "message_id": 2}],
            },
        )

    def retry(self) -> None:
        """Advance the fake clock past the retry window and run once."""
        self.now += 4000
        self.outbox.once()

    def test_duplicate_and_all_copy_ack(self) -> None:
        """Duplicate publications and full copy acks apply exactly once."""
        self.enqueue()
        self.enqueue()
        self.receipt()
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "applied"
        assert not self.outbox.once()
        assert len(self.calls) == 1

    def test_publication_before_card(self) -> None:
        """A publication without its card waits for the immutable receipt."""
        self.enqueue()
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "WAIT_RECEIPT"
        self.receipt()
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_races_and_restart(self) -> None:
        """Transport races stay pending and a restarted outbox still applies."""
        self.enqueue()
        self.receipt()
        for status in (404, 409, 500):
            self.status = status
            self.retry()
            assert self.outbox.snapshot("e")["state"] == "pending"
        self.outbox = links.Links(
            self.store, self.http, clock=lambda: self.now, guarded_protocol=True
        )
        self.status = 200
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_partial_readback_not_desired_state(self) -> None:
        """A partial readback keeps the episode pending, then still applies."""
        self.enqueue()
        self.receipt()
        self.outbox.request = lambda *_args, **_kw: (
            200,
            {
                "key": "Alert/pod/ns/name",
                "spi_url": self.publication()["html_url"],
                "updated": [],
                "pending": [{"chat_id": 1, "message_id": 2}],
            },
        )
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "COPIES_PENDING"
        self.outbox.request = self.http
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_timeout_secret_safe(self) -> None:
        """A transport timeout surfaces only a safe, secret-free error."""
        self.enqueue()
        self.receipt()

        def fail(*_args: object, **_kwargs: object) -> None:
            msg = "X-Internal-Token: secret-value"
            raise TimeoutError(msg)

        self.outbox.request = fail
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "DELIVERY_UNKNOWN"
        assert "secret-value" not in str(self.outbox.snapshot("e"))

    def test_lease_recovery(self) -> None:
        """A crashed lease re-acquires only after the old lease expires."""
        self.enqueue()
        self.receipt()
        with self.store.db() as c:
            c.execute("UPDATE spi_links SET owner='crashed',lease=1100")
        assert not self.outbox.once()
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_episode_and_stale_revision(self) -> None:
        """A legacy receipt waits, and stale revisions cannot ack new ones."""
        self.enqueue()
        self.outbox.record_card_receipt(
            "e", {"key": "legacy", "copies": [{"chat_id": 1, "message_id": 2}]}
        )
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "WAIT_IMMUTABLE_RECEIPT"
        assert not any(c[0] == "POST" for c in self.calls)
        self.outbox.record_primary_publication(
            "resolved",
            "e",
            PROMOTED_REVISION,
            self.publication(
                id=8, html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-8"
            ),
        )
        self.enqueue()
        assert self.outbox.snapshot("e")["revision"] == PROMOTED_REVISION

    def test_out_of_order_completion_cannot_ack_new_revision(self) -> None:
        """An out-of-order completion never acks the newer revision."""
        self.enqueue()
        self.receipt()
        original = self.http

        def racing(
            method: str,
            path: str,
            **kwargs: object,
        ) -> tuple[int, object]:
            """Replay the original transport, promoting to revision 2 on POST."""
            if method == "POST":
                self.outbox.record_primary_publication(
                    "resolved",
                    "e",
                    PROMOTED_REVISION,
                    self.publication(
                        id=8,
                        html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-8",
                    ),
                )
            return original(method, path, **kwargs)

        self.outbox.request = racing
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "pending"
        assert self.outbox.snapshot("e")["revision"] == PROMOTED_REVISION

    def test_two_minute_outage_lost_ack_and_restart(self) -> None:
        """Backend A disappears.

        B has the same durable card state even after the process restarts;
        retries must target that card, revision and copies.
        """
        self.enqueue()
        self.receipt()
        committed: set[tuple[object, ...]] = set()
        requests: list[tuple[object, ...]] = []

        def service(
            method: str,
            path: str,
            json: dict[str, object],
        ) -> tuple[int, object]:
            """Fake the backend card service, losing the first acknowledgement."""
            assert (method, path) == ("POST", "/v1/cards/links")
            if self.now < OUTAGE_RECOVERY_AT:
                raise ConnectionRefusedError
            key = (
                json["key"],
                json["revision"],
                json["url"],
                tuple(
                    (x["chat_id"], x["message_id"])
                    for x in cast("list[dict[str, object]]", json["expected_copies"])
                ),
            )
            requests.append(key)
            if key not in committed:
                committed.add(key)
                msg = "lost acknowledgement from B"
                raise TimeoutError(msg)
            return 200, {"key": json["key"], "updated": json["expected_copies"], "pending": []}

        self.outbox.request = service
        for self.now in range(1000, OUTAGE_RECOVERY_AT):
            self.outbox.once()
            assert self.outbox.snapshot("e")["state"] == "pending"
        for self.now in range(OUTAGE_RECOVERY_AT, OUTAGE_RETRY_SPAN):
            self.outbox.once()
            if committed:
                break
        assert len(committed) == 1
        assert self.outbox.snapshot("e")["state"] == "pending"
        reopened = core.Store(Path(self.tmp.name) / "db")
        self.outbox = links.Links(reopened, service, clock=lambda: self.now, guarded_protocol=True)
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"
        assert requests == [requests[0]] * RETRY_REQUEST_COUNT
        assert not self.outbox.once()

    def test_legacy_bot_blocked(self) -> None:
        """The legacy unguarded bot is blocked before any transport call."""
        self.enqueue()
        self.receipt()
        self.outbox.guarded = False
        self.outbox.once()
        assert self.calls == []
        assert self.outbox.snapshot("e")["error"] == "BOT_GUARD_REQUIRED"

    def test_urls(self) -> None:
        """Only the reviewed repository issue and comment URLs are trusted."""
        assert (
            links.primary_url(
                self.publication(
                    kind="issue", html_url="https://github.com/alchemmist/homelab/issues/42"
                )
            )
            == "https://github.com/alchemmist/homelab/issues/42"
        )
        hostile: list[dict[str, object]] = [
            {"role": "artifact"},
            {"html_url": "https://github.com/alchemmist/homelab/issues/42"},
            {"html_url": "https://evil/issues/42#issuecomment-7"},
            {"id": 8},
            {"html_url": cast("str", self.publication()["html_url"]) + "?token=x"},
        ]
        for changes in hostile:
            with pytest.raises(ValueError, match="INVALID_PRIMARY"):
                links.primary_url(self.publication(**changes))

    def test_atomic_rollback(self) -> None:
        """A failed caller transaction rolls the recorded publication back."""

        def roll_back(connection: object) -> None:
            """Record inside the caller transaction, then abort it."""
            self.outbox.record_primary_publication(
                "event", "e", 1, self.publication(), connection=connection
            )
            raise RuntimeError

        with pytest.raises(RuntimeError), self.store.db() as c:
            roll_back(c)
        assert self.outbox.snapshot("e") is None


if __name__ == "__main__":
    unittest.main()
