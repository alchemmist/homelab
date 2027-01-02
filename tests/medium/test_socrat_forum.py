"""Verify the chart's kubelet expansion contract and private collector job."""

import json
import runpy
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_forum_destinations() -> None:
    """Verify typed IDs, first-match routing, and the DM rollback render."""
    for mode in ("mixed", "dm", "forum"):
        rendered = subprocess.run(
            [
                "helm",
                "template",
                "socrat-bot",
                "charts/socrat-bot",
                "-f",
                "deploy/socrat-bot/values.yaml",
                *([] if mode == "forum" else ["--set", f"forum.mode={mode}", "--set", "boundedAlerts=false"]),
            ],
            cwd=ROOT,
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        ).stdout
        manifest = next(
            obj
            for obj in yaml.safe_load_all(rendered)
            if obj and obj["kind"] == "Deployment" and obj["metadata"]["name"] == "socrat-bot"
        )
        env = manifest["spec"]["template"]["spec"]["containers"][0]["env"]
        names = [entry["name"] for entry in env]
        index = names.index("BOT_DESTINATIONS")
        assert names.index("TELEGRAM_OWNER_ID") < index and names.index("FORUM_CHAT_ID") < index
        assert env[names.index("FORUM_CHAT_ID")]["valueFrom"]["secretKeyRef"] == {
            "name": "socrat-bot-forum-v1",
            "key": "chat-id",
        }
        raw = env[index]["value"]
        config = json.loads(
            raw.replace("$(FORUM_CHAT_ID)", "-1001234567890").replace("$(TELEGRAM_OWNER_ID)", "42")
        )
        assert config["mode"] == mode
        assert config.get("exclude_dm", []) == ([42] if mode == "mixed" else [])
        topics = config["destinations"]
        assert all(t["chat_id"] == -1001234567890 for t in topics.values())
        assert len({t["message_thread_id"] for t in topics.values()}) == len(topics) == 7
        assert {k: v["message_thread_id"] for k, v in topics.items()} == {
            "alerts.asap": 6,
            "infra.events": 12,
            "gpu.events": 37,
            "cluster.operations": 13,
            "cluster.reports": 9,
            "socrat.news": 14,
            "releases.events": 4,
        }
        assert {t["title"] for t in topics.values()} == {
            "ASAP", "Alerts", "Releases", "News", "GPU", "Reports", "Operations"
        }
        if mode == "dm":
            assert "rules" not in config and "default" not in config
            continue
        assert config["default"] == ["infra.events"]
        assert config["rules"][0] == {
            "labels": {"urgency": "immediate", "impact_confirmed": "true"},
            "targets": ["alerts.asap"],
        }
        assert all(set(r["targets"]) <= topics.keys() for r in config["rules"])
        assert all("alerts.asap" not in r["targets"] for r in config["rules"][1:])
        for name in ("SocratBotAmqpGrantUnavailable", "SocratRequiredHddMountUnobserved"):
            for extra in ({}, {"urgency": "immediate"}, {"impact_confirmed": "true"}):
                labels = {"severity": "critical", "alertname": name, **extra}
                match = next(r for r in config["rules"] if r["labels"].items() <= labels.items())
                assert match["targets"] == ["infra.events"]


def test_forum_scrape() -> None:
    """One internal-only target on repeated bundle builds."""
    add = runpy.run_path(str(ROOT / "scripts/otel-scrape-config.py"))["add_forum_scrape"]
    result = add({"scrape_configs": []})
    assert add(result) == result
    assert result["scrape_configs"][0]["metrics_path"] == "/internal/forum-metrics"
