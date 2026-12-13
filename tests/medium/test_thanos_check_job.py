"""Validate the inert Job and the separate observer's atomic lease handoff."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.thanos_migration.check_job import render
from scripts.thanos_migration.health import HealthLease
from scripts.thanos_migration.observer import RECOVERY_SECONDS, REQUIRED, Observation
from scripts.thanos_migration.publication import LeasePublisher

RUN = "test-read-01"


def test_render_is_isolated_and_inert() -> None:
    policy, job = json.loads(json.dumps(render(RUN, "b" * 64)))
    spec = job["spec"]
    assert spec["suspend"] is True
    assert spec["backoffLimit"] == 0
    assert spec["activeDeadlineSeconds"] > 0
    pod = spec["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["automountServiceAccountToken"] is False
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-5"}
    (container,) = pod["containers"]
    assert container["image"] == (
        "harbor.socrat.alchemmist.xyz/homelab/thanos-check@sha256:"
        "382847493c75a3cdf2253f9bca30411494a39ab532a75e914babf8c86a5f5da6"
    )
    assert pod["imagePullSecrets"] == [{"name": "thanos-check-harbor-pull"}]
    assert container["securityContext"]["readOnlyRootFilesystem"]
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert {v["mountPath"] for v in container["volumeMounts"] if not v["readOnly"]} == {"/evidence"}
    mounts = {v["name"]: v for v in pod["volumes"]}
    assert mounts["observer"]["persistentVolumeClaim"]["readOnly"]
    assert mounts["trust"]["secret"]["items"] == [{"key": "ca.crt", "path": "ca.crt"}]
    assert {v["secret"]["secretName"] for v in mounts.values() if "secret" in v} == {
        "thanos-warm-store-reader",
        "thanos-warm-s5-store-reader",
        "thanos-warm-api-tls",
        f"s5-check-{RUN}-review",
    }
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["CHECK_RUN_ID"] == RUN and env["CHECK_REVIEW_SHA256"] == "b" * 64
    network = policy["spec"]
    assert (
        network["podSelector"]["matchLabels"].items()
        <= spec["template"]["metadata"]["labels"].items()
    )
    assert network["ingress"] == []
    stores, dns = network["egress"]
    assert stores["ports"] == [{"protocol": "TCP", "port": 9000}]
    assert {peer["podSelector"]["matchLabels"]["app"] for peer in stores["to"]} == {
        "thanos-warm-api",
        "thanos-warm-s5-api",
    }
    assert {port["port"] for port in dns["ports"]} == {53}


@pytest.mark.parametrize(
    ("run", "review"),
    [("../other", "b" * 64), (RUN, "*")],
)
def test_reject_unbound_runs(run: str, review: str) -> None:
    with pytest.raises(ValueError, match="invalid run"):
        render(run, review)


def test_renewal_uses_oldest_signal_and_revokes_on_veto(tmp_path: Path) -> None:
    publisher = LeasePublisher(tmp_path, RUN)
    path = tmp_path / "health.json"
    now = RECOVERY_SECONDS
    gate = HealthLease(path, RUN, clock=lambda: now)
    assert not gate()
    with patch("scripts.thanos_migration.publication.time") as clock:
        for tick in range(0, now + 1, 5):
            clock.time.return_value = clock.monotonic.return_value = tick
            signals = dict.fromkeys(REQUIRED, Observation(True, tick))
            signals["disk_budget"] = Observation(True, tick - 7)
            assert publisher.update(signals) is (tick == now)
        assert gate()
        assert not HealthLease(path, "other", clock=lambda: now)()
        assert not HealthLease(path, RUN, clock=lambda: now + 3)()
        clock.time.return_value = clock.monotonic.return_value = now + 1
        signals = dict.fromkeys(REQUIRED, Observation(True, now))
        signals["auth"] = Observation(False, now)
        assert not publisher.update(signals)
        assert not gate()
        assert list(tmp_path.iterdir()) == [path]


def test_image_matches_suspended_job_and_excludes_writer_modules() -> None:
    directory = Path(__file__).resolve().parents[2] / "deploy/storage/thanos-warm-seed/check-image"
    lines = (directory / "Dockerfile").read_text().splitlines()
    stages = [line.split()[1] for line in lines if line.startswith("FROM ")]
    assert stages and len(set(stages)) == 1 and "@sha256:" in stages[0]
    assert "USER 65532:65532" in lines
    entrypoint = json.loads(lines[-1].removeprefix("ENTRYPOINT "))
    _, job = json.loads(json.dumps(render(RUN, "b" * 64)))
    assert entrypoint == job["spec"]["template"]["spec"]["containers"][0]["command"]
    install, cleanup = [line for line in lines if line.startswith("RUN ")]
    assert cleanup == "RUN python3 -m pip uninstall --yes pip"
    for flag in ("--no-index", "--require-hashes", "--no-deps", "--only-binary=:all:"):
        assert flag in install.split()
    modules = {
        token for line in lines if line.startswith("COPY scripts/") for token in line.split()[1:-1]
    }
    assert modules == {
        f"scripts/thanos_migration/{name}.py"
        for name in (
            "check_object",
            "health",
            "inventory",
            "readback",
            "receipt",
            "source",
            "stage",
        )
    }
