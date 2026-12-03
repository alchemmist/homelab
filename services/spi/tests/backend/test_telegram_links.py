from __future__ import annotations

import collections.abc
import importlib.util
import tempfile
import types
import unittest
from pathlib import Path
from typing import cast
from typing import override

import pytest

FILES: Path = Path(__file__).resolve().parents[2] / "backend"


def load(name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, FILES / (name + ".py"))
    if spec is None:
        raise RuntimeError(name + " is not an importable module file")
    module = importlib.util.module_from_spec(spec)
    if spec.loader is None:
        raise RuntimeError(name + " has no importer")
    spec.loader.exec_module(module)
    return module


core, links = load("core"), load("telegram_links")


class OutboxTest(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = core.Store(Path(self.tmp.name) / "db")
        self.now = 1000
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self.item = dict(
            link_protocol=1,
            episode="e",
            generation=1,
            copies=[
                dict(
                    chat_id=1,
                    message_id=2,
                    delivery_state="applied",
                    applied_revision=1,
                    applied_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-7",
                )
            ],
        )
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
        self.calls.append((method, path, kwargs))
        return self.status, self.item if method == "GET" else dict(
            key="Alert/pod/ns/name", updated=[dict(chat_id=1, message_id=2)], pending=[]
        )

    def publication(self, **changes: object) -> dict[str, object]:
        return dict(
            dict(
                kind="comment",
                role="primary",
                issue_number=42,
                id=7,
                html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-7",
            ),
            **changes,
        )

    def enqueue(self) -> None:
        self.outbox.record_primary_publication("event", "e", 1, self.publication())

    def receipt(self) -> None:
        self.outbox.record_card_receipt(
            "e",
            dict(
                key="Alert/pod/ns/name",
                episode="e",
                immutable_key=True,
                copies=[dict(chat_id=1, message_id=2)],
            ),
        )

    def retry(self) -> None:
        self.now += 4000
        self.outbox.once()

    def test_duplicate_and_all_copy_ack(self) -> None:
        self.enqueue()
        self.enqueue()
        self.receipt()
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "applied"
        assert not self.outbox.once()
        assert len(self.calls) == 1

    def test_publication_before_card(self) -> None:
        self.enqueue()
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "WAIT_RECEIPT"
        self.receipt()
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_races_and_restart(self) -> None:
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
        self.enqueue()
        self.receipt()
        self.outbox.request = lambda *a, **kw: (
            200,
            dict(
                key="Alert/pod/ns/name",
                spi_url=self.publication()["html_url"],
                updated=[],
                pending=[dict(chat_id=1, message_id=2)],
            ),
        )
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "COPIES_PENDING"
        self.outbox.request = self.http
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_timeout_secret_safe(self) -> None:
        self.enqueue()
        self.receipt()

        def fail(*a: object, **kw: object) -> None:
            msg = "X-Internal-Token: secret-value"
            raise TimeoutError(msg)

        self.outbox.request = fail
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "DELIVERY_UNKNOWN"
        assert "secret-value" not in str(self.outbox.snapshot("e"))

    def test_lease_recovery(self) -> None:
        self.enqueue()
        self.receipt()
        with self.store.db() as c:
            c.execute("UPDATE spi_links SET owner='crashed',lease=1100")
        assert not self.outbox.once()
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"

    def test_episode_and_stale_revision(self) -> None:
        self.enqueue()
        self.outbox.record_card_receipt(
            "e", dict(key="legacy", copies=[dict(chat_id=1, message_id=2)])
        )
        self.outbox.once()
        assert self.outbox.snapshot("e")["error"] == "WAIT_IMMUTABLE_RECEIPT"
        assert not any(c[0] == "POST" for c in self.calls)
        self.outbox.record_primary_publication(
            "resolved",
            "e",
            2,
            self.publication(
                id=8, html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-8"
            ),
        )
        self.enqueue()
        assert self.outbox.snapshot("e")["revision"] == 2

    def test_out_of_order_completion_cannot_ack_new_revision(self) -> None:
        self.enqueue()
        self.receipt()
        original = self.http

        def racing(
            method: str,
            path: str,
            **kwargs: object,
        ) -> tuple[int, object]:
            if method == "POST":
                self.outbox.record_primary_publication(
                    "resolved",
                    "e",
                    2,
                    self.publication(
                        id=8,
                        html_url="https://github.com/alchemmist/homelab/issues/42#issuecomment-8",
                    ),
                )
            return original(method, path, **kwargs)

        self.outbox.request = racing
        self.outbox.once()
        assert self.outbox.snapshot("e")["state"] == "pending"
        assert self.outbox.snapshot("e")["revision"] == 2

    def test_two_minute_outage_lost_ack_and_restart(self) -> None:
        # Backend A disappears. B has the same durable card state even after
        # the process restarts; retries must target that card, revision and copies.
        self.enqueue()
        self.receipt()
        committed, requests = set(), []

        def service(
            method: str,
            path: str,
            json: dict[str, object],
        ) -> tuple[int, object]:
            assert (method, path) == ("POST", "/v1/cards/links")
            if self.now < 1120:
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
            return 200, dict(key=json["key"], updated=json["expected_copies"], pending=[])

        self.outbox.request = service
        for self.now in range(1000, 1120):
            self.outbox.once()
            assert self.outbox.snapshot("e")["state"] == "pending"
        for self.now in range(1120, 1300):
            self.outbox.once()
            if committed:
                break
        assert len(committed) == 1
        assert self.outbox.snapshot("e")["state"] == "pending"
        reopened = core.Store(Path(self.tmp.name) / "db")
        self.outbox = links.Links(reopened, service, clock=lambda: self.now, guarded_protocol=True)
        self.retry()
        assert self.outbox.snapshot("e")["state"] == "applied"
        assert requests == [requests[0]] * 2
        assert not self.outbox.once()

    def test_legacy_bot_blocked(self) -> None:
        self.enqueue()
        self.receipt()
        self.outbox.guarded = False
        self.outbox.once()
        assert self.calls == []
        assert self.outbox.snapshot("e")["error"] == "BOT_GUARD_REQUIRED"

    def test_urls(self) -> None:
        assert (
            links.primary_url(
                self.publication(
                    kind="issue", html_url="https://github.com/alchemmist/homelab/issues/42"
                )
            )
            == "https://github.com/alchemmist/homelab/issues/42"
        )
        hostile: list[dict[str, object]] = [
            dict(role="artifact"),
            dict(html_url="https://github.com/alchemmist/homelab/issues/42"),
            dict(html_url="https://evil/issues/42#issuecomment-7"),
            dict(id=8),
            dict(html_url=cast("str", self.publication()["html_url"]) + "?token=x"),
        ]
        for changes in hostile:
            with pytest.raises(ValueError):
                links.primary_url(self.publication(**changes))

    def test_atomic_rollback(self) -> None:
        with pytest.raises(RuntimeError), self.store.db() as c:
            self.outbox.record_primary_publication(
                "event", "e", 1, self.publication(), connection=c
            )
            raise RuntimeError
        assert self.outbox.snapshot("e") is None


if __name__ == "__main__":
    unittest.main()
