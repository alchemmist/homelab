"""End-to-end delivery integration: durable links, receipts and reconciliation."""

import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, cast, override
from unittest.mock import Mock

import pytest
import test_triage as fixture
from core import Failure, Store, normalize
from service import Engine
from telegram_delivery import Delivery
from telegram_links import Links


class LinkSnapshots(Protocol):
    """Published-link snapshot store used by the delivery fixtures."""

    def snapshot(self, episode: object) -> dict[str, object]:
        """Return the published snapshot record for one episode."""
        ...


class DeliveryHandle(Protocol):
    """Duck-type of telegram_delivery.Delivery returned by the pair fixture."""

    github: Mock
    links: LinkSnapshots

    def backfill(self) -> object:
        """Re-run delivery for completed jobs."""
        ...

    def receipt(self, event: object, payload: dict[str, object]) -> object:
        """Ingest one delivery receipt event."""
        ...


# A repeated resolved episode settles on its second revision; a backfilled
# completed job lands on the fourth stage.
SECOND_REVISION = 2
COMPLETE_STAGE = 4


def _link_row(links: Links, episode: str) -> dict[str, object]:
    """Return one published snapshot row the surrounding assertion requires."""
    row = links.snapshot(episode)
    assert row is not None
    return row


class DeliveryIntegrationTests(unittest.TestCase):
    """Integration tests for delivery linking, receipts and reconciliation."""

    # Attributes provided by the fixture.EngineTests.setUp delegation below.
    store: Store
    github: Mock
    model: Mock
    engine: Engine
    links: Links

    @override
    def setUp(self) -> None:
        """Create the temporary store and an enabled delivery under test."""
        fixture.EngineTests.setUp(cast("fixture.EngineTests", self))
        self.links = Links(self.store, Mock(), guarded_protocol=True)
        self.engine.delivery = SimpleNamespace(links=self.links, signal=Mock())
        self.engine.write = True

    @override
    def tearDown(self) -> None:
        """Remove the temporary store."""
        fixture.EngineTests.tearDown(cast("fixture.EngineTests", self))

    def process(self, e: dict[str, object] | None = None, through: int = 4) -> str:
        """Advance the engine through its fixture stages and return the key."""
        key: str = fixture.EngineTests.process(cast("fixture.EngineTests", self), e, through)
        return key

    def test_new_issue_is_durably_linked_before_artifacts(self) -> None:
        """A new issue persists its primary link before artifacts are sent."""
        self.github.request.return_value = {
            "number": 7,
            "id": 70,
            "html_url": "https://github.com/alchemmist/homelab/issues/7",
        }
        key = self.process()
        r = self.store.get(key)
        result = cast("dict[str, object]", r["result"])
        assert cast("dict[str, object]", result["primary_publication"])["kind"] == "issue"
        assert (
            cast("dict[str, object]", self.links.snapshot(cast("str", r["episode"])))["url"]
            == self.github.request.return_value["html_url"]
        )

    def test_matched_issue_points_to_exact_primary_comment_not_root(self) -> None:
        """A matched issue links the exact primary comment, never the root issue."""
        self.model.match.return_value = {"candidates": [{"number": 7}]}
        self.model.analyze.return_value = fixture.report(7)
        url = "https://github.com/alchemmist/homelab/issues/7#issuecomment-777"
        self.github.request.return_value = {"id": 777, "html_url": url}
        key = self.process()
        assert _link_row(self.links, cast("str", self.store.get(key)["episode"]))["url"] == url
        self.engine.run("publish", key)
        assert self.github.request.call_count == 1

    def test_ambiguous_comment_reconciles_exact_url_without_second_write(self) -> None:
        """An ambiguous comment reconciles to the exact URL without a second write."""
        key = self.process(through=3)
        self.github.request.side_effect = Failure("UPSTREAM_NETWORK_ERROR")
        with pytest.raises(Failure):
            self.engine.run("publish", key)
        url = "https://github.com/alchemmist/homelab/issues/7#issuecomment-778"
        self.github.reconcile.return_value = 7
        self.github.primary_reference.return_value = {
            "kind": "comment",
            "role": "primary",
            "issue_number": 7,
            "id": 778,
            "html_url": url,
        }
        with self.store.db() as c:
            c.execute("UPDATE jobs SET available=0,lease=0")
        self.store.claim()
        self.engine.run("publish", key)
        assert self.github.request.call_count == 1
        assert _link_row(self.links, cast("str", self.store.get(key)["episode"]))["url"] == url

    def test_save_primary_rolls_back_state_when_outbox_write_fails(self) -> None:
        """Failing the outbox write rolls the primary link back with the state."""
        key = self.process(through=3)
        before = self.store.get(key)["result"]
        mock_links = cast("Mock", self.links)
        mock_links.record_primary_publication = Mock(side_effect=RuntimeError("db fault"))
        with pytest.raises(RuntimeError):
            self.engine.save_primary(
                key,
                dict(cast("dict[str, object]", before)),
                fixture.event(),
                {
                    "kind": "issue",
                    "role": "primary",
                    "issue_number": 7,
                    "id": 70,
                    "html_url": "https://github.com/alchemmist/homelab/issues/7",
                },
            )
        assert self.store.get(key)["result"] == before

    def test_orphan_resolved_is_analyzed_instead_of_dropped_when_links_required(
        self,
    ) -> None:
        """Required links keep an orphan resolved event queued for analysis."""
        self.github.request.return_value = {
            "number": 7,
            "id": 70,
            "html_url": "https://github.com/alchemmist/homelab/issues/7",
        }
        key = self.process(fixture.event("resolved"))
        self.model.analyze.assert_called_once()
        row = _link_row(self.links, cast("str", self.store.get(key)["episode"]))
        assert row["revision"] == SECOND_REVISION

    def test_lost_receipt_callback_recovers_by_immutable_episode(self) -> None:
        """A lost receipt callback recovers delivery through the immutable episode key."""
        delivery = Delivery(self.store, "test", enabled=True)
        e = fixture.event()
        episode = cast("str", e["episode"])
        key = "Test/spi/" + episode
        delivery.links.record_primary_publication(
            cast("str", e["event_key"]),
            episode,
            1,
            {
                "kind": "issue",
                "role": "primary",
                "issue_number": 7,
                "id": 70,
                "html_url": "https://github.com/alchemmist/homelab/issues/7",
            },
        )
        cast("Mock", delivery).request = Mock(
            return_value=(
                200,
                {
                    "cards": [
                        {
                            "key": key,
                            "episode": episode,
                            "immutable_key": True,
                            "copies": [{"chat_id": 1, "message_id": 3, "text_stored": True}],
                        }
                    ]
                },
            )
        )
        delivery.discover()
        with self.store.db() as c:
            row = c.execute(
                "SELECT receipt FROM spi_card_receipts WHERE episode=?", (episode,)
            ).fetchone()
            assert row

    def test_discovery_repairs_existing_empty_receipt(self) -> None:
        """Discovery repairs an existing receipt that arrived empty."""
        delivery = Delivery(self.store, "test", enabled=True)
        e = fixture.event()
        episode = cast("str", e["episode"])
        receipt = {
            "key": "Test/spi/" + episode,
            "episode": episode,
            "immutable_key": True,
            "copies": [],
        }
        delivery.receipt(e, receipt)
        delivery.links.record_primary_publication(
            cast("str", e["event_key"]),
            episode,
            1,
            {
                "kind": "issue",
                "role": "primary",
                "issue_number": 7,
                "id": 70,
                "html_url": "https://github.com/alchemmist/homelab/issues/7",
            },
        )
        copies = [{"chat_id": 1, "message_id": 3}]
        cast("Mock", delivery).request = Mock(
            return_value=(200, {"cards": [{**receipt, "copies": copies}]})
        )
        assert delivery.discover()
        with self.store.db() as c:
            row = c.execute(
                "SELECT receipt FROM spi_card_receipts WHERE episode=?", (episode,)
            ).fetchone()
            assert row is not None
            stored = row[0]
        assert json.loads(stored)["copies"] == copies
        assert not delivery.discover()

    def test_new_recipient_receipt_requeues_applied_target(self) -> None:
        """A new recipient on an applied target requeues delivery for it."""
        e = fixture.event()
        self.links.record_primary_publication(
            cast("str", e["event_key"]),
            cast("str", e["episode"]),
            1,
            {
                "kind": "issue",
                "role": "primary",
                "issue_number": 7,
                "id": 70,
                "html_url": "https://github.com/alchemmist/homelab/issues/7",
            },
        )
        base = {
            "key": "Test/spi/" + cast("str", e["episode"]),
            "episode": e["episode"],
            "immutable_key": True,
            "copies": [{"chat_id": 1, "message_id": 3}],
        }
        self.links.record_card_receipt(cast("str", e["episode"]), base)
        with self.store.db() as c:
            c.execute("UPDATE spi_links SET state='applied'")
        self.links.record_card_receipt(
            cast("str", e["episode"]), {**base, "copies": [{"chat_id": 2, "message_id": 4}]}
        )
        assert _link_row(self.links, cast("str", e["episode"]))["state"] == "pending"

    def test_closed_issue_resolution_preserves_exact_existing_comment(self) -> None:
        """Resolving a closed issue preserves the exact existing comment."""
        self.model.match.return_value = {"candidates": [{"number": 7}]}
        self.model.analyze.return_value = fixture.report(7)
        url = "https://github.com/alchemmist/homelab/issues/7#issuecomment-777"
        self.github.request.return_value = {"id": 777, "html_url": url}
        key = self.process()
        self.github.request.return_value = {
            "id": 70,
            "number": 7,
            "state": "closed",
            "html_url": "https://github.com/alchemmist/homelab/issues/7",
        }
        self.process(fixture.event("resolved"))
        row = _link_row(self.links, cast("str", self.store.get(key)["episode"]))
        assert row["url"] == url
        assert row["revision"] == 1

    def test_discovery_failure_does_not_block_ready_link(self) -> None:
        """Discovery failures never block a link that is already ready."""
        d = Delivery(self.store, "test", enabled=True)
        e = fixture.event()
        other = fixture.event(start="2026-11-03T14:00:00Z")
        pub = {
            "kind": "issue",
            "role": "primary",
            "issue_number": 7,
            "id": 70,
            "html_url": "https://github.com/alchemmist/homelab/issues/7",
        }
        for event in [e, other]:
            d.links.record_primary_publication(
                cast("str", event["event_key"]), cast("str", event["episode"]), 1, pub
            )
        key = "Test/spi/" + cast("str", other["episode"])
        d.receipt(
            other,
            {
                "key": key,
                "episode": other["episode"],
                "immutable_key": True,
                "copies": [{"chat_id": 1, "message_id": 2}],
            },
        )
        cast("Mock", d).request = Mock(side_effect=TimeoutError("private-token"))
        d.discover()
        d.links.request = Mock(
            return_value=(
                200,
                {"key": key, "updated": [{"chat_id": 1, "message_id": 2}], "pending": []},
            )
        )
        # Missing receipt backs off independently; ready episode is then eligible.
        for _ in range(2):
            d.links.once()
        assert (
            cast("dict[str, object]", d.links.snapshot(cast("str", other["episode"])))["state"]
            == "applied"
        )

    def test_fallback_ingress_identity_matches_python_including_unicode_and_microseconds(
        self,
    ) -> None:
        """Fallback ingress identity matches Python formatting, unicode and microseconds."""
        for start in [
            "2026-11-03T13:00:00Z",
            "2026-11-03T13:00:00.123456Z",
            "2026-11-03T16:00:00+03:00",
        ]:
            raw = {
                "status": "firing",
                "startsAt": start,
                "labels": {
                    "alertname": "Test",
                    "unicode": "café 🚀",
                    "2": "b",
                    "10": "a",
                    "🚀": "v",
                    "\ue000": "w",
                },
                "annotations": {},
            }
            value = json.loads(
                subprocess.check_output(
                    [
                        "node",
                        "-e",
                        "const {identity}=require('"
                        "./integrations/n8n/extensions/SpiEventIdentity');"
                        "const x=JSON.parse(process.argv[1]);"
                        "console.log(JSON.stringify(identity('test',x)))",
                        json.dumps(raw),
                    ],
                    text=True,
                    cwd=Path(__file__).resolve().parents[2],
                )
            )
            event = normalize({"source": "test", "alert": raw})
            assert value == {"event_key": event["event_key"], "episode": event["episode"]}

    def test_pre_migration_completed_job_backfills_only_trusted_reference(self) -> None:
        """A pre-migration completed job backfills only a trusted reference."""
        self.engine.delivery = None
        self.github.request.return_value = {"number": 7}
        key = self.process()
        d = Delivery(self.store, "test", enabled=True)
        e = cast("dict[str, object]", self.store.get(key)["event"])
        episode = cast("str", e["episode"])
        d.receipt(
            e,
            {
                "key": "Test/spi/" + episode,
                "episode": episode,
                "immutable_key": True,
                "copies": [{"chat_id": 1, "message_id": 3}],
            },
        )
        d.github = Mock()
        url = "https://github.com/alchemmist/homelab/issues/7#issuecomment-99"
        d.github.primary_reference.return_value = {
            "kind": "comment",
            "role": "primary",
            "issue_number": 7,
            "id": 99,
            "html_url": url,
        }
        assert d.backfill()
        d.github.request.assert_not_called()
        assert cast("dict[str, object]", d.links.snapshot(episode))["url"] == url
        assert self.store.get(key)["state"] == "complete"
        assert self.store.get(key)["stage"] == COMPLETE_STAGE

    def historical_pair(self) -> tuple[DeliveryHandle, dict[str, object]]:
        """Build a delivery plus event seeded with firing and resolved history."""
        d: DeliveryHandle = cast("DeliveryHandle", Delivery(self.store, "test", enabled=True))
        d.github = Mock()
        for status in ["firing", "resolved"]:
            e = fixture.event(status)
            self.store.enqueue(e)
            self.store.save(cast("str", e["event_key"]), 4, {}, state="complete", issue=7)
        e = fixture.event()
        d.receipt(
            e,
            {
                "key": "Test/spi/" + cast("str", e["episode"]),
                "episode": e["episode"],
                "immutable_key": True,
                "copies": [{"chat_id": 1, "message_id": 3}],
            },
        )
        return d, e

    def test_historical_resolved_failure_then_firing_then_resolved_converges(self) -> None:
        """Resolved failure, firing then resolved converges to one complete episode."""
        d, e = self.historical_pair()

        def reference(marker: str, _issue: int) -> dict[str, object]:
            """Return a fixed delivery reference, failing for the resolved marker."""
            if cast("str", fixture.event("resolved")["event_key"]) in marker:
                msg = "UPSTREAM_NETWORK_ERROR"
                raise Failure(msg)
            return {
                "kind": "comment",
                "role": "primary",
                "issue_number": 7,
                "id": 99,
                "html_url": "https://github.com/alchemmist/homelab/issues/7#issuecomment-99",
            }

        # Force recovery order: resolved temporarily unavailable, then firing.
        with self.store.db() as c:
            c.execute(
                "UPDATE jobs SET created=created+10 WHERE id=?",
                (fixture.event("resolved")["event_key"],),
            )
        d.github.primary_reference.side_effect = reference
        d.backfill()
        d.backfill()
        assert d.links.snapshot(e["episode"])["revision"] == 1
        d.github.primary_reference.side_effect = None
        url = "https://github.com/alchemmist/homelab/issues/7#issuecomment-100"
        d.github.primary_reference.return_value = {
            "kind": "comment",
            "role": "primary",
            "issue_number": 7,
            "id": 100,
            "html_url": url,
        }
        with self.store.db() as c:
            c.execute("UPDATE spi_primary_backfill SET available=0")
        d.backfill()
        assert d.links.snapshot(e["episode"])["revision"] == SECOND_REVISION
        assert d.links.snapshot(e["episode"])["url"] == url
        assert not d.backfill()  # late firing cannot downgrade revision2

    def test_historical_resolved_becomes_complete_after_firing(self) -> None:
        """A historical resolved event completes the episode after firing."""
        d, e = self.historical_pair()
        resolved = fixture.event("resolved")
        with self.store.db() as c:
            c.execute("UPDATE jobs SET state='retry' WHERE id=?", (resolved["event_key"],))
        d.github.primary_reference.return_value = {
            "kind": "issue",
            "role": "primary",
            "issue_number": 7,
            "id": 7,
            "html_url": "https://github.com/alchemmist/homelab/issues/7",
        }
        d.backfill()
        assert d.links.snapshot(e["episode"])["revision"] == 1
        with self.store.db() as c:
            c.execute("UPDATE jobs SET state='complete' WHERE id=?", (resolved["event_key"],))
        url = "https://github.com/alchemmist/homelab/issues/7#issuecomment-100"
        d.github.primary_reference.return_value = {
            "kind": "comment",
            "role": "primary",
            "issue_number": 7,
            "id": 100,
            "html_url": url,
        }
        d.backfill()
        assert d.links.snapshot(e["episode"])["url"] == url
        assert d.links.snapshot(e["episode"])["revision"] == SECOND_REVISION

    def test_historical_resolved_without_publication_keeps_valid_firing(self) -> None:
        """A resolved event without publication keeps the firing record valid."""
        d, e = self.historical_pair()
        with self.store.db() as c:
            c.execute(
                "UPDATE jobs SET created=created+10 WHERE id=?",
                (fixture.event("resolved")["event_key"],),
            )

        def reference(marker: str, _issue: int) -> dict[str, object]:
            """Return a fixed delivery reference, failing for the resolved marker."""
            if cast("str", fixture.event("resolved")["event_key"]) in marker:
                msg = "PRIMARY_PUBLICATION_MISSING"
                raise Failure(msg)
            return {
                "kind": "issue",
                "role": "primary",
                "issue_number": 7,
                "id": 7,
                "html_url": "https://github.com/alchemmist/homelab/issues/7",
            }

        d.github.primary_reference.side_effect = reference
        d.backfill()
        d.backfill()
        assert d.links.snapshot(e["episode"])["revision"] == 1
