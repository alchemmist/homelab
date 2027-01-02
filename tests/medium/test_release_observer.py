"""Verify that CI and GitOps alone cannot attest deployment readiness."""

import runpy
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
observer = runpy.run_path(str(ROOT / "charts/socrat-bot/files/release_observer.py"))
SHA = "a" * 40
IMAGE = "repo@sha256:" + "b" * 64
STAMP = "2027-01-01T10:00:00Z"
CONFIG = {"since": STAMP, "project": "test", "production": "prod", "container": "bot"}
RUN = {
    "id": 42,
    "run_number": 209,
    "run_attempt": 1,
    "event": "push",
    "head_branch": "main",
    "head_sha": SHA,
    "created_at": STAMP,
    "run_started_at": STAMP,
    "status": "completed",
    "conclusion": "success",
}


def deployment():
    """Return a fully rolled out pinned image."""
    return {
        "metadata": {
            "generation": 5,
            "annotations": {
                "socrat.io/release-sha": SHA,
                "socrat.io/release-image": IMAGE,
            },
        },
        "spec": {
            "replicas": 1,
            "template": {"spec": {"containers": [{"name": "bot", "image": IMAGE}]}},
        },
        "status": {
            "observedGeneration": 5,
            "replicas": 1,
            "updatedReplicas": 1,
            "readyReplicas": 1,
            "availableReplicas": 1,
        },
    }


def test_stage_evidence():
    """Do not infer prestable, deployment or rollback from workflow success."""
    prod = deployment()
    stages = observer["snapshots"]
    assert list(stages(CONFIG, RUN, {"prod": prod})) == [
        ("built", None),
        ("production", None),
    ]
    config = {**CONFIG, "prestable": "pre"}
    prod["status"]["updatedReplicas"] = 0
    assert list(stages(config, RUN, {"prod": prod, "pre": deployment()})) == [
        ("built", None),
        ("prestable", None),
    ]
    prod["status"]["conditions"] = [
        {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"}
    ]
    assert list(stages(CONFIG, RUN, {"prod": prod}))[-1] == ("failed", "production")
    prod = deployment()
    prod["metadata"]["annotations"]["socrat.io/release-sha"] = "b" * 40
    assert list(stages(CONFIG, RUN, {"prod": prod})) == [("built", None)]
    prod["metadata"]["annotations"]["socrat.io/rollback-of"] = SHA
    assert list(stages(CONFIG, RUN, {"prod": prod}))[-1] == ("rollback", None)
    prod["status"]["observedGeneration"] = 4
    assert list(stages(CONFIG, RUN, {"prod": prod})) == [("built", None)]


def test_identity_and_history():
    """Redelivery keeps immutable envelopes; no branch or historical replay."""
    commands = observer["commands"]
    now = datetime.fromisoformat(STAMP)
    args = (CONFIG, [RUN], {"prod": deployment()}, now)
    first = list(commands(*args))
    assert first[0]["payload"]["body"]["number"] == 209
    assert first == list(commands(*args)) and first[0]["id"] != first[1]["id"]
    assert not list(commands(CONFIG, [{**RUN, "head_branch": "dev"}], {}, now))
    assert not list(
        commands({**CONFIG, "since": "2027-01-02T00:00:00Z"}, [RUN], {}, now)
    )
    assert not list(
        commands(CONFIG, [RUN], {}, datetime.fromisoformat("2027-01-03T00:00:00Z"))
    )
    failed = list(commands(CONFIG, [{**RUN, "conclusion": "failure"}], {}, now))
    assert failed[0]["payload"]["body"]["failure"] == "pipeline"


def test_observer_scope():
    """Use Kubernetes LocalObjectReferences and isolate publisher credentials."""
    import subprocess

    import yaml

    docs = yaml.safe_load_all(
        subprocess.check_output(
            [
                "helm",
                "template",
                "socrat-bot",
                "charts/socrat-bot",
                "-n",
                "socrat-bot",
                "-f",
                "deploy/socrat-bot/values.yaml",
                "--show-only",
                "templates/release-observer.yaml",
            ],
            cwd=ROOT,
            timeout=30,
        )
    )
    rendered = [doc for doc in docs if doc]
    roles = {
        doc["metadata"]["namespace"]: doc["rules"][0]["resourceNames"]
        for doc in rendered
        if doc["kind"] == "Role"
    }
    assert roles == {
        "identity": ["authwall"],
        "automation": ["spi-triage"],
        "socrat-bot": ["socrat-bot"],
    }
    objects = {doc["kind"]: doc for doc in rendered}
    pod = objects["Deployment"]["spec"]["template"]["spec"]
    assert pod["imagePullSecrets"] == [{"name": "socrat-bot-harbor-pull"}]
    assert [v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v] == [
        "socrat-rabbitmq-bot-releases"
    ]
    for role in (doc for doc in rendered if doc["kind"] == "Role"):
        assert role["rules"] == [
            {
                "apiGroups": ["apps"],
                "resources": ["deployments"],
                "resourceNames": roles[role["metadata"]["namespace"]],
                "verbs": ["get"],
            }
        ]


def test_publish_retry(monkeypatch):
    """Retry broker startup without creating new command IDs."""
    import asyncio
    from unittest.mock import AsyncMock

    cycle = AsyncMock(side_effect=[ConnectionError(), None])
    publish = observer["publish"]
    monkeypatch.setitem(publish.__globals__, "cycle", cycle)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    events = [{"id": "stable"}]
    asyncio.run(publish(events, {}))
    assert cycle.await_count == 2
    assert all(call.args[0] is events for call in cycle.await_args_list)


def test_match_release_paths_only():
    """Do not announce unrelated quality runs on the same SHA."""
    config = {"since": STAMP, "projects": {"spi": {"workflow": "spi-release.yml"}}}
    release = dict(RUN, path=".github/workflows/spi-release.yml")
    other = dict(RUN, path=".github/workflows/quality-graph.yml")
    [(service, selected)] = observer["service_runs"](config, [release, other])
    assert service["project"] == "spi" and selected == [release]
