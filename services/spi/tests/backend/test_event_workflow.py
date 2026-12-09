"""Offline contract tests: never contact n8n, Telegram, or the SPI worker.

The rendered triage workflow has exactly this many nodes, and the sync
walks two list pages before refusing creation when nothing matches.
"""

import copy
import importlib.util
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import ModuleType
from typing import Protocol, cast, override
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT.parent.parent
RELATIVE = "integrations/n8n/triage-workflow.json"

WORKFLOW_NODE_COUNT = 10
EMPTY_LIST_PAGE_CALLS = 2


def _load_module(name: str, path: Path) -> ModuleType:
    """Load one audited module by file location for the offline contract tests."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SyncCall(Protocol):
    """Duck-type of a mock call record captured from the fake API."""

    args: tuple[object, ...]


sys.path.insert(0, str(ROOT / "integrations/n8n"))
sync = _load_module("spi_event_sync", ROOT / "integrations/n8n/sync_spi.py")
runner = _load_module("quality_common", REPO / "ci/quality/common.py")


class EventWorkflowTests(unittest.TestCase):
    """Offline workflow-manifest, render and sync contract tests."""

    @override
    def setUp(self) -> None:
        """Load the shipped workflow manifest."""
        self.workflow = json.loads((ROOT / RELATIVE).read_text())
        self.mapping = {"worker": {"id": "existing-worker-id", "name": "SPI worker internal"}}

    def test_authenticated_immediate_webhook_and_linear_pipeline(self) -> None:
        """Verify the webhook authenticates and the pipeline stays linear.

        The trigger's webhookId must equal its id: n8n otherwise
        reports the workflow active but registers no production hook.
        The five native stage URLs use the reviewed Service VIP pinned
        by 52f0eb5e7 (DNS-independent fenced RPC, see docs/n8n/spi
        docs).
        """
        w = self.workflow
        nodes = {n["name"]: n for n in w["nodes"]}
        assert not any("schedule" in n["type"].lower() for n in w["nodes"])
        trigger = nodes["Dispatch Triage Job"]
        assert trigger["id"] == "9c393df1-a66f-41bf-acaf-b2b66f31a393"
        assert trigger["webhookId"] == trigger["id"]
        assert trigger["type"] == "CUSTOM.socratSpiDispatchWebhook"
        assert trigger["parameters"] == {"path": "spi-incident-triage-dispatch"}
        chain = [
            "Dispatch Triage Job",
            "Claim Triage Job",
            "Select Claimed Job",
            "Match Open SPI",
            "Collect Evidence",
            "Analyze Incident",
            "Publish SPI",
        ]
        assert set(nodes) == set(chain) | {
            "Route Stage Outcome",
            "Wait For Admission",
            "Resume Pinned Stage",
        }
        assert len(nodes) == WORKFLOW_NODE_COUNT
        original_ids = [
            "9c393df1-a66f-41bf-acaf-b2b66f31a393",
            "ace6035e-4fe4-4742-a2ac-e48d24fecf04",
            "e7d658f0-698a-4a49-b66c-2b5c3336b52c",
            "1f4819ea-709f-4a56-8ffe-22f6396ac78b",
            "0f300417-871e-4478-8af5-c067e051209b",
            "10869f3b-8aa7-4ba2-b185-3a35c921cabf",
            "656d32a2-5cdd-475b-b9a4-53d6f289832b",
        ]
        assert [nodes[n]["id"] for n in chain] == original_ids

        def targets(name: str) -> list[list[object]]:
            """Collect the fan-out target names for every output of one node."""
            return [[x["node"] for x in output] for output in w["connections"][name]["main"]]

        assert targets("Dispatch Triage Job") == [["Claim Triage Job"]]
        assert targets("Claim Triage Job") == [["Select Claimed Job"]]
        assert targets("Select Claimed Job") == [["Route Stage Outcome"]]
        assert targets("Route Stage Outcome") == [["Wait For Admission"], ["Resume Pinned Stage"]]
        assert targets("Wait For Admission") == [["Resume Pinned Stage"]]
        assert targets("Resume Pinned Stage") == [[n] for n in chain[3:]] + [[]]
        for name in chain[3:]:
            assert targets(name) == [["Select Claimed Job"]]
        assert nodes["Wait For Admission"]["type"] == "n8n-nodes-base.wait"
        assert "INVALID_SPI_WAIT_ENVELOPE" in nodes["Select Claimed Job"]["parameters"]["jsCode"]
        for name, endpoint in [
            ("Claim Triage Job", "claim"),
            ("Match Open SPI", "match"),
            ("Collect Evidence", "collect"),
            ("Analyze Incident", "analyze"),
            ("Publish SPI", "publish"),
        ]:
            node = nodes[name]
            p = node["parameters"]
            assert p["url"] == "http://spi-triage.automation.svc.cluster.local:8080/" + endpoint
            assert p["method"] == "POST"
            assert p["genericAuthType"] == "httpHeaderAuth"
            assert p["authentication"] == "genericCredentialType"
            assert p["options"]["timeout"] == (20000 if endpoint == "claim" else 1920000)
            assert p["jsonBody"] == (
                "={{ JSON.stringify({execution_id: String($execution.id), "
                "workflow_revision: 'durable-v1'}) }}"
                if endpoint == "claim"
                else "={{ JSON.stringify($json) }}"
            )
            assert node["credentials"] == trigger["credentials"]
            assert not node.get("retryOnFail", False)
        assert w["settings"] == {
            "errorWorkflow": "iZn7biFh6321a1w8",
            "executionOrder": "v1",
            "timezone": "Europe/Moscow",
            "executionTimeout": 21600,
            "saveExecutionProgress": True,
            "saveDataSuccessExecution": "all",
            "saveDataErrorExecution": "all",
            "saveManualExecutions": True,
        }

    def test_dispatch_execution_persistence_defense_in_depth(self) -> None:
        """Authenticated trigger strips secret headers; requested history stays enabled."""
        settings = self.workflow["settings"]
        for key in ("saveDataSuccessExecution", "saveDataErrorExecution"):
            assert settings[key] == "all"
        for key in ("saveManualExecutions", "saveExecutionProgress"):
            assert settings[key] is True

    def test_actual_envelope_validator_rejects_unknown_and_early_terminal(self) -> None:
        """Verify the envelope validator rejects unknown or early terminal entries.

        The node route runs through the reviewed subprocess dispatcher
        on a resolved path.
        """
        code = next(n for n in self.workflow["nodes"] if n["name"] == "Select Claimed Job")[
            "parameters"
        ]["jsCode"]
        base = {
            "contract": 1,
            "status": "deferred",
            "job_id": "a" * 64,
            "execution_id": "1234",
            "workflow_revision": "durable-v1",
            "fence": "b" * 64,
            "stage": "match",
            "due_at": time.time() + 80,
            "deadline": time.time() + 21600,
            "code": "LLM_ADMISSION_DEFERRED",
        }
        inputs = [
            base,
            {**base, "code": "WORKER_ADMISSION_DEFERRED"},
            {**base, "code": "GITHUB_READ_TIMEOUT"},
            {**base, "code": "LLM_INVALID_EVIDENCE_REFERENCE"},
            {**base, "code": "UNKNOWN"},
            {**base, "due_at": "tomorrow"},
            {**base, "execution_id": "9999"},
            {**base, "status": "complete", "outcome": "complete"},
            {**base, "status": "complete", "stage": "publish", "outcome": "complete"},
            {"contract": 1, "status": "empty", "job_id": ""},
        ]
        js = (
            'const run=new Function("items","$execution",'
            + json.dumps(code)
            + ");const inputs="
            + json.dumps(inputs)
            + ";console.log(JSON.stringify(inputs.map(x=>{try{return run([{json:x}],"
            '{id:"1234"}).length}catch(e){return "error"}})));'
        )
        node = shutil.which("node")
        assert node is not None
        stdout = runner.command([node, "-e", js]).stdout
        assert stdout is not None
        results = json.loads(stdout)
        assert results == [1, 1, 1, "error", "error", "error", "error", "error", 1, 0]

    def test_render_reuses_worker_identity_without_mutating_template(self) -> None:
        """Verify render reuses the worker identity without mutating it."""
        original = copy.deepcopy(self.workflow)
        rendered = sync.render(self.workflow, self.mapping)
        for node in rendered["nodes"]:
            if "credentials" in node:
                assert node["credentials"] == {"httpHeaderAuth": self.mapping["worker"]}
        assert self.workflow == original
        with pytest.raises(RuntimeError, match="Missing private SPI credential mapping: worker"):
            sync.render(self.workflow, {})

    def run_sync(self, pages: list[dict[str, object]]) -> tuple[dict[str, object], list[SyncCall]]:
        """Run the sync over scripted API pages and return results and calls."""
        with tempfile.TemporaryDirectory() as config:
            Path(config, "spi-credentials.json").write_text(json.dumps(self.mapping))
            with (
                patch.object(sync, "CONFIG", Path(config)),
                patch.object(sync, "api", side_effect=pages) as api,
            ):
                result: dict[str, object] = sync.sync(RELATIVE)
                calls: list[SyncCall] = cast("list[SyncCall]", api.call_args_list)
                return result, calls

    def test_sync_updates_existing_id_on_later_page_without_activation(self) -> None:
        """Verify sync updates ids on later pages without new activations."""
        result, calls = self.run_sync(
            [
                {"data": [], "nextCursor": "next/page"},
                {
                    "data": [
                        {
                            "name": self.workflow["name"],
                            "id": "original-id",
                            "active": False,
                        }
                    ]
                },
                {"id": "original-id", "name": self.workflow["name"]},
            ]
        )
        assert result["id"] == "original-id"
        assert calls[1].args == ("GET", "workflows?limit=250&cursor=next%2Fpage")
        put_body = cast("dict[str, object]", calls[-1].args[2])
        assert cast("tuple[object, object, object]", calls[-1].args)[:2] == (
            "PUT",
            "workflows/original-id",
        )
        assert set(put_body) == {"name", "nodes", "connections", "settings"}
        assert put_body["nodes"] == sync.render(self.workflow, self.mapping)["nodes"]

    def test_sync_refuses_active_or_ambiguous_workflows_before_write(self) -> None:
        """Verify sync refuses active or ambiguous workflows before any write."""
        for entries in [
            [{"name": self.workflow["name"], "id": "original-id", "active": True}],
            [{"name": self.workflow["name"], "id": str(i), "active": False} for i in range(2)],
        ]:
            with self.subTest(entries=entries), pytest.raises(RuntimeError):
                self.run_sync([{"data": entries}])

    def test_sync_refuses_missing_original_without_write(self) -> None:
        """Verify sync refuses creation when no original workflow matches."""
        with tempfile.TemporaryDirectory() as config:
            Path(config, "spi-credentials.json").write_text(json.dumps(self.mapping))
            with (
                patch.object(sync, "CONFIG", Path(config)),
                patch.object(
                    sync, "api", side_effect=[{"data": [], "nextCursor": "next"}, {"data": []}]
                ) as api,
            ):
                with pytest.raises(RuntimeError, match="refusing creation"):
                    sync.sync(RELATIVE)
                assert api.call_count == EMPTY_LIST_PAGE_CALLS
                assert all(call.args[0] == "GET" for call in api.call_args_list)

    def test_sync_refuses_duplicate_names_across_pages(self) -> None:
        """Verify sync refuses one workflow name listed on two pages."""
        entry = {"name": self.workflow["name"], "id": "original-id", "active": False}
        with pytest.raises(RuntimeError, match="Ambiguous workflow name"):
            self.run_sync(
                [{"data": [entry], "nextCursor": "next"}, {"data": [dict(entry, id="other")]}]
            )


if __name__ == "__main__":
    unittest.main()
