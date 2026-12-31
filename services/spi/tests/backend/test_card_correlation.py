"""Offline correlation and shipped-splitter contract tests.

The webhook handoff timeout stays at the shipped
RECEIPT_HANDOFF_TIMEOUT_MS, the duplicated raw receipt is
stored exactly DUPLICATE_RECEIPT_ROWS times, and the shipped
splitter fans each alert out into exactly
SPLIT_ITEMS_PER_ALERT items. The node route runs through the
reviewed subprocess dispatcher on a resolved path.
"""

import importlib
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import cast, override

import pytest

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT.parent.parent

RECEIPT_HANDOFF_TIMEOUT_MS = 5000
DUPLICATE_RECEIPT_ROWS = 2
SPLIT_ITEMS_PER_ALERT = 2


def _load_module(name: str, path: Path) -> ModuleType:
    """Load one audited module by file location for the offline contract tests."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "backend"))
core = importlib.import_module("core")
correlation = importlib.import_module("card_correlation")
runner = _load_module("quality_common", REPO / "ci/quality/common.py")

record_receipt = correlation.record_receipt
normalize = core.normalize
Store = core.Store


class CorrelationTests(unittest.TestCase):
    """Telegram receipt correlation identity and the actual n8n splitter."""

    @override
    def setUp(self) -> None:
        """Open a scratch store and build the raw alertmanager payload."""
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "jobs.sqlite")
        receipt: dict[str, object] = {
            "key": "Test/cluster",
            "copies": [{"chat_id": 1, "message_id": 2}, {"chat_id": 3, "message_id": 4}],
        }
        labels: dict[str, object] = {"alertname": "Test", "secret": "private"}
        alert: dict[str, object] = {
            "status": "firing",
            "startsAt": "2026-01-01T00:00:00Z",
            "fingerprint": "",
            "labels": labels,
            "annotations": {},
        }
        self.alert = alert
        self.receipt = receipt
        self.payload: dict[str, object] = {
            "version": 1,
            "source": "https://am.example",
            "alert": alert,
            "receipt": receipt,
        }

    @override
    def tearDown(self) -> None:
        """Remove the scratch store."""
        self.tmp.cleanup()

    def test_restart_duplicates_raw_identity_and_copies(self) -> None:
        """A restart re-records the raw identity but keeps copies private."""
        expected = normalize(self.payload)
        path_slot = "path"
        for store in [self.store, Store(getattr(self.store, path_slot))]:
            result = record_receipt(store, self.payload)
            assert result["event_key"] == expected["event_key"]
        with self.store.db() as connection:
            assert (
                connection.execute("SELECT count(*) FROM telegram_receipts").fetchone()[0]
                == DUPLICATE_RECEIPT_ROWS
            )
        pg_url = cast("str | None", getattr(self.store, "pg_url", None))
        if not pg_url:
            assert b"private" not in Path(getattr(self.store, path_slot)).read_bytes()
        else:
            with self.store.db() as connection:
                fetched = connection.execute("SELECT * FROM telegram_receipts").fetchall()
                assert "private" not in str(fetched)

    def test_resolved_flap_and_unknown(self) -> None:
        """Resolved flaps share an episode; unknown receipts get their own."""
        firing = record_receipt(self.store, self.payload)
        self.alert["status"] = "resolved"
        resolved = record_receipt(self.store, self.payload)
        assert firing["episode"] == resolved["episode"]
        assert firing["event_key"] != resolved["event_key"]
        self.alert["startsAt"] = "2026-01-02T00:00:00Z"
        self.payload["receipt"] = {"error": {"message": "private"}}
        new = record_receipt(self.store, self.payload)
        assert new["episode"] != firing["episode"]
        assert new["state"] == "unknown"

    def test_invalid_copy_and_empty_receipt(self) -> None:
        """Malformed copies fail closed; empty receipts are honest unknowns."""
        self.receipt["copies"] = [{"chat_id": 1, "message_id": "2"}]
        with pytest.raises(core.Failure):
            record_receipt(self.store, self.payload)
        self.receipt["copies"] = []
        assert record_receipt(self.store, self.payload)["state"] == "unknown"

    def test_workflow_graph_and_actual_splitter(self) -> None:
        """The shipped workflow hands one receipt off and splits real alerts."""
        work = json.loads((ROOT / "integrations/n8n/alert-workflow.json").read_text())
        assert len(work["nodes"]) == 1
        assert not work["connections"]
        assert work["nodes"][0]["type"] == "CUSTOM.socratAmqpAlertWebhook"
        work = json.loads((ROOT / "integrations/n8n/alert-workflow-http.json").read_text())
        nodes = {n["name"]: n for n in work["nodes"]}
        assert nodes["Alertmanager Webhook"]["id"] == "c0ffee00-0001-4000-8000-000000000001"
        handoff = nodes["Record Telegram Receipt"]
        assert handoff["credentials"]["httpHeaderAuth"]["id"] == "SPI_WORKER_CREDENTIAL_ID"
        assert handoff["parameters"]["options"]["timeout"] == RECEIPT_HANDOFF_TIMEOUT_MS
        assert (
            "$('One item per alert').itemMatching(index)"
            in nodes["Prepare Telegram Receipt"]["parameters"]["jsCode"]
        )
        assert ".first()" not in handoff["parameters"]["jsonBody"]
        assert (
            work["connections"]["Post Telegram Message"]["main"][0][0]["node"]
            == "Prepare Telegram Receipt"
        )
        assert (
            work["connections"]["Prepare Telegram Receipt"]["main"][0][0]["node"]
            == "Record Telegram Receipt"
        )
        assert nodes["Post Telegram Message"]["onError"] == "continueRegularOutput"
        script = nodes["One item per alert"]["parameters"]["jsCode"]
        self.alert["endsAt"] = "2026-01-01T01:00:00Z"
        js = (
            "const items = "
            + json.dumps(
                [
                    {
                        "json": {
                            "body": {
                                "externalURL": "https://am.example",
                                "alerts": [self.alert, self.alert],
                            }
                        }
                    }
                ]
            )
            + ";\nconsole.log(JSON.stringify((function(){"
            + script
            + "})()));"
        )
        node = shutil.which("node")
        assert node is not None
        stdout = runner.command([node, "-e", js]).stdout
        assert stdout is not None
        output = json.loads(stdout)
        assert len(output) == SPLIT_ITEMS_PER_ALERT
        for item in output:
            assert item["json"]["source"] == "https://am.example"
            for field in ["startsAt", "endsAt", "fingerprint"]:
                assert item["json"]["alert"][field] == self.alert[field]


if __name__ == "__main__":
    unittest.main()
