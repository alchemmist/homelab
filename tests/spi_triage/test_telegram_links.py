"""Tests for the SPI triage Telegram link helpers."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Never, override

import pytest

FILES = Path(__file__).resolve().parents[2] / "charts/spi-triage/files"


def load(name: str) -> ModuleType:
    """Load one chart module by file location."""
    spec = importlib.util.spec_from_file_location(name, FILES / (name + ".py"))
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader = spec.loader
    assert loader is not None
    loader.exec_module(module)
    return module


core, links = load("core"), load("telegram_links")


class OutboxTest(unittest.TestCase):
    """Tests for Telegram outbox link generation."""

    @override
    def setUp(self) -> None:
        """Create the telegram link fixture."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = core.Store(Path(self.tmp.name) / "db")
        self.now = 1000
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self.item = {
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

    def http(self, method: str, path: str, **kwargs: object) -> tuple[int, dict[str, object]]:
        """Record calls and answer with a canned response."""
        self.calls.append((method, path, kwargs))
        return self.status, self.item if method == "GET" else {
            "key": "Alert/pod/ns/name",
            "updated": [{"chat_id": 1, "message_id": 2}],
            "pending": [],
        }

    def publication(self, **changes: object) -> dict[str, object]:
        """Build a publication dict with optional overrides."""
        return dict(
            {
                "kind": "comment",
                "role": "primary",
                "issue_number": 42,
                "id": 7,
                "html_url": "https://github.com/alchemmist/homelab/issues/42#issuecomment-7",
            },
            **changes,
        )

    def enqueue(self) -> None:
        """Record the fixture publication in the outbox."""
        self.outbox.record_primary_publication("event", "e", 1, self.publication())

    def receipt(self) -> None:
        """Record a card receipt for the fixture publication."""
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
        """Advance the clock past the retry interval."""
        self.now += 4000
        self.outbox.once()

    def test_duplicate_and_all_copy_ack(self) -> None:
        """Verify duplicate receipts are ignored and all copies acknowledged."""
        self.enqueue()
        self.enqueue()
        self.receipt()
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "applied"
        assert not self.outbox.once()
        assert len(self.calls) == 1

    def test_publication_before_card(self) -> None:
        """Verify the publication precedes the card delivery."""
        self.enqueue()
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "WAIT_RECEIPT"
        self.receipt()
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_races_and_restart(self) -> None:
        """Verify delivery races and restart behavior."""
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
        """Verify partial readbacks are not accepted as desired state."""
        self.enqueue()
        self.receipt()

        def readback(*_a: object, **_kw: object) -> tuple[int, dict[str, object]]:
            return (
                200,
                {
                    "key": "Alert/pod/ns/name",
                    "spi_url": self.publication()["html_url"],
                    "updated": [],
                    "pending": [{"chat_id": 1, "message_id": 2}],
                },
            )

        method = "request"
        setattr(self.outbox, method, readback)
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "COPIES_PENDING"
        method = "request"
        setattr(self.outbox, method, self.http)
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_timeout_secret_safe(self) -> None:
        """Verify timeouts expose no secrets."""
        self.enqueue()
        self.receipt()

        def fail(*_a: object, **_kw: object) -> Never:
            msg = "X-Internal-Token: secret-value"
            raise TimeoutError(msg)

        method = "request"
        setattr(self.outbox, method, fail)
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "DELIVERY_UNKNOWN"
        assert "secret-value" not in str(self.outbox.snapshot("e"))

    def test_lease_recovery(self) -> None:
        """Verify expired delivery leases are recovered."""
        self.enqueue()
        self.receipt()
        with self.store.db() as c:
            c.execute("UPDATE spi_links SET owner='crashed',lease=1100")
        assert not self.outbox.once()
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_episode_and_stale_revision(self) -> None:
        """Verify episode handling and stale revision rejection.

        Episode "e" lands on its second revision after
        re-publication.
        """
        revision_two = 2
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
            revision_two,
            self.publication(
                id=8,
                html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-8",
            ),
        )
        self.enqueue()
        assert self.outbox.snapshot("e")["revision"] == revision_two

    def test_out_of_order_completion_cannot_ack_new_revision(self) -> None:
        """Verify out-of-order completions cannot ack newer revisions.

        Episode "e" sits on the second revision even after the
        racing POST.
        """
        self.enqueue()
        self.receipt()
        original = self.http
        revision_two = 2

        def racing(method: str, path: str, **kwargs: object) -> tuple[int, dict[str, object]]:
            if method == "POST":
                self.outbox.record_primary_publication(
                    "resolved",
                    "e",
                    revision_two,
                    self.publication(
                        id=8,
                        html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-8",
                    ),
                )
            return original(method, path, **kwargs)

        method = "request"
        setattr(self.outbox, method, racing)
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "pending"
        assert self.outbox.snapshot("e")["revision"] == revision_two

    def test_legacy_bot_blocked(self) -> None:
        """Verify legacy bots are blocked."""
        self.enqueue()
        self.receipt()
        self.outbox.guarded = False
        self.outbox.once()
        assert self.calls == []
        assert self.outbox.snapshot("e")["error"] == "BOT_GUARD_REQUIRED"

    def test_urls(self) -> None:
        """Verify generated telegram URLs."""
        assert (
            links.primary_url(
                self.publication(
                    kind="issue",
                    html_url="https://github.com/alchemmist/homelab/issues/42",
                )
            )
            == "https://github.com/alchemmist/homelab/issues/42"
        )
        changes: list[dict[str, object]] = [
            {"role": "artifact"},
            {"html_url": "https://github.com/alchemmist/homelab/issues/42"},
            {"html_url": "https://evil/issues/42#issuecomment-7"},
            {"id": 8},
        ]
        html_url = self.publication()["html_url"]
        assert isinstance(html_url, str)
        changes.append({"html_url": html_url + "?token=x"})
        for change in changes:
            with pytest.raises(ValueError, match="INVALID_PRIMARY"):
                links.primary_url(self.publication(**change))

    def test_atomic_rollback(self) -> None:
        """Verify atomic delivery rollback."""

        def record_then_abort(c: object) -> None:
            self.outbox.record_primary_publication(
                "event", "e", 1, self.publication(), connection=c
            )
            abort_reason = "rollback probe"
            raise RuntimeError(abort_reason)

        with pytest.raises(RuntimeError, match="rollback probe"), self.store.db() as c:
            record_then_abort(c)
        assert self.outbox.snapshot("e") is None


if __name__ == "__main__":
    unittest.main()
