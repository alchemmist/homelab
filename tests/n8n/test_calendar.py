"""Tests for the n8n calendar workflow sync module."""

import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from typing import TypedDict, cast, override

import pytest

BASE = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("sync", BASE / "scripts/n8n/sync.py")
assert spec is not None
assert spec.loader is not None
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class Node(TypedDict, total=False):
    """Shape of a rendered n8n workflow node."""

    type: str
    name: str
    parameters: dict[str, object]
    retryOnFail: bool


class Workflow(TypedDict):
    """Shape of a rendered n8n workflow document."""

    nodes: "list[Node]"


class CalendarTests(unittest.TestCase):
    """Tests for the n8n calendar workflow template."""

    @override
    def setUp(self) -> None:
        """Load the rendered calendar workflow fixture."""
        self.template = json.loads((BASE / "docs/n8n/calendar-voice-reminder.json").read_text())
        self.creds = {
            k: {"id": "test-id", "name": "Test"}
            for k in ["googleCalendarOAuth2Api", "yandexStationApi"]
        }

    def render(self) -> Workflow:
        """Render the workflow under the validated test inputs."""
        return cast(
            "Workflow",
            sync.render_workflow(
                self.template,
                self.creds,
                {"calendar_ids": ["primary", "work@example.test"]},
            ),
        )

    def test_render_scoped_native_node(self) -> None:
        """Verify the workflow renders the scoped native node."""
        w = self.render()
        raw = json.dumps(w)
        assert "REPLACE_WITH_" not in raw
        assert "httpCustomAuth" not in raw
        rendered_nodes = 6
        assert len(w["nodes"]) == rendered_nodes
        calls = [n for n in w["nodes"] if n["type"] == "CUSTOM.yandexStation"]
        assert len(calls) == 1
        assert calls[0]["parameters"]["text"] == "={{ $json.text }}"
        assert not calls[0]["retryOnFail"]
        assert "iot.quasar.yandex.ru" not in raw
        assert "xToken" not in raw

    def test_raw_internal_http_forbidden(self) -> None:
        """Verify raw internal HTTP request nodes are forbidden."""
        for url in [
            "https://iot.quasar.yandex.ru/m/user/scenarios/x/actions",
            "http://api.iot.yandex.net/v1.0/scenarios/x/actions",
            "https://api.iot.yandex.net.evil.test/v1.0/scenarios/x/actions",
        ]:
            w = self.render()
            w["nodes"].append({"type": "n8n-nodes-base.httpRequest", "parameters": {"url": url}})
            with pytest.raises(RuntimeError):
                sync.require_yandex_policy(w)

    def test_missing_auth_rejected(self) -> None:
        """Verify a node without the prepared auth is rejected."""
        with pytest.raises(RuntimeError):
            sync.render_workflow(self.template, {}, {})

    def test_maintenance_renews_without_speech(self) -> None:
        """Verify session maintenance renews silently, not over speech."""
        t = json.loads((BASE / "docs/n8n/yandex-session-maintenance.json").read_text())
        w = sync.render_workflow(t, self.creds, {})
        n = next(n for n in w["nodes"] if n["type"] == "CUSTOM.yandexStation")
        assert n["parameters"]["operation"] == "check"
        assert not cast("bool", n["parameters"]["forceRefresh"])

    def test_failed_call_does_not_mark(self) -> None:
        """Verify a failed voice call does not mark attendance."""
        code = next(n for n in self.render()["nodes"] if n["name"] == "Mark Announced")[
            "parameters"
        ]["jsCode"]
        harness = 'const s={};const f=new Function("items","$getWorkflowStaticData","$",'
        decline = (
            'try{f([{json:{status:"error"}}],()=>s,'
            '()=>({itemMatching:()=>({json:{dedupKey:"a"}})}));process.exit(1)}catch(e){};'
        )
        accept = 'f([{json:{status:"ok"}}],()=>s,()=>({itemMatching:()=>({json:{dedupKey:"a"}})}));'
        script = (
            harness
            + json.dumps(code)
            + ");"
            + decline
            + "if(s.voiced.a)process.exit(2);"
            + accept
            + "if(!s.voiced.a)process.exit(3);"
        )
        subprocess.check_call(["node", "-e", script])

    def test_due_matching_and_dedup(self) -> None:
        """Verify due-event matching and per-episode deduplication."""
        code = next(n for n in self.render()["nodes"] if n["name"] == "Match Due Reminders")[
            "parameters"
        ]["jsCode"]
        event = {
            "id": "event-test",
            "summary": "Meeting",
            "start": {"dateTime": "2026-11-03T14:00:00+03:00"},
            "reminders": {
                "useDefault": False,
                "overrides": [{"method": "popup", "minutes": 10}],
            },
        }
        harness = (
            'Date.now=()=>Date.parse("2026-11-03T13:50:00+03:00");const s={};'
            'const f=new Function("items","$getWorkflowStaticData",'
        )
        payloads = json.dumps(event)
        script = (
            harness
            + json.dumps(code)
            + ");const a=f([{json:"
            + payloads
            + "}],()=>s);if(a.length!==1)process.exit(1);"
            "s.voiced[a[0].json.dedupKey]=Date.now();if(f([{json:"
            + payloads
            + "}],()=>s).length)process.exit(2);"
        )
        subprocess.check_call(["node", "-e", script])


if __name__ == "__main__":
    unittest.main()


def test_private_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a changed private answer even when one resolver is unavailable."""
    from unittest.mock import Mock

    monkeypatch.delenv("N8N_API_RESOLVE_ADDRESS", raising=False)
    answer = subprocess.CompletedProcess([], 0, "10.250.0.41\n")
    run = Mock(side_effect=[answer, subprocess.TimeoutExpired("dig", 4), answer])
    monkeypatch.setattr(subprocess, "run", run)
    args = sync.transport()
    assert args[:4] == ["curl", "-q", "--noproxy", "*"]
    assert args[-2:] == ["--resolve", "n8n.socrat.alchemmist.xyz:443:10.250.0.41"]
    assert not {"--insecure", "--location", "--retry"}.intersection(args)
    assert [c.args[0][-3:] for c in run.call_args_list] == [
        ["@" + server, "n8n.socrat.alchemmist.xyz.", "A"] for server in sync.PRIVATE_RESOLVERS
    ]


@pytest.mark.parametrize(
    "bad", ["", "10.250.0.3", "192.0.2.1", "10.250.0.1\n10.250.0.3", "alias.example."]
)
def test_private_mismatch_never_calls_api(bad: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even two matching answers must not mask a conflicting third one."""
    from unittest.mock import Mock

    monkeypatch.delenv("N8N_API_RESOLVE_ADDRESS", raising=False)
    run = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0, row) for row in ["10.250.0.1", "10.250.0.1", bad]
        ]
    )
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=AssertionError("unexpected key read")))
    with pytest.raises((RuntimeError, ValueError)):
        sync.api("GET", "example")
    assert all(c.args[0][0] == "dig" for c in run.call_args_list)


def test_no_implicit_public_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Insufficient replies require explicit operator action, not retrying a mutation."""
    from unittest.mock import Mock

    monkeypatch.delenv("N8N_API_RESOLVE_ADDRESS", raising=False)
    run = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0, "10.250.0.1"),
            subprocess.CompletedProcess([], 9),
            subprocess.CompletedProcess([], 9),
        ]
    )
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="unavailable"):
        sync.transport()
    monkeypatch.setenv("N8N_API_RESOLVE_ADDRESS", "192.0.2.1")
    assert sync.transport()[-1] == "n8n.socrat.alchemmist.xyz:443:192.0.2.1"
    monkeypatch.setenv("N8N_API_RESOLVE_ADDRESS", "192.0.2.1,192.0.2.2")
    with pytest.raises(ValueError):
        sync.transport()
