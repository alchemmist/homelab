"""Offline render contracts for one-shot Job collection in the platform charts.

kube-linter flags every standalone Job whose finished Job object and Pods stay
in the API forever (job-ttl-seconds-after-finished). Each chart below renders
that Job from its own values, so the contract is checked on the rendered
interface instead of on template text. The TTL is the cluster-side collection
path and it bounds how long a failed one-shot run stays diagnosable.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

import yaml

if TYPE_CHECKING:
    from tests.tavrik_contract import Node

ROOT = Path(__file__).resolve().parents[1]

# Seconds a finished one-shot Job stays readable before the control plane
# collects it. One hour covers a human-sized response to a failed run while
# still guaranteeing that nothing accumulates indefinitely.
ONE_SHOT_TTL_SECONDS = 3600
KUBE_VERSION = "1.36.0"

# release, chart, values (repo-relative), namespace, Jobs that must expire.
ONE_SHOT_RELEASES = (
    (
        "monori",
        "charts/monori",
        "deploy/monori/values.yaml",
        "monori",
        ("monori-schema", "monori-sync-image-cache"),
    ),
    (
        "thanos",
        "charts/thanos",
        "charts/thanos/alert-graphs.values.yaml",
        "cattle-monitoring-system",
        ("thanos-warm-s1-volume-check-v2", "thanos-warm-s5-volume-check-v1"),
    ),
)

# Thanos recurring work belongs to CronJobs, which collect their own Jobs.
THANOS_CHART = "charts/thanos"
THANOS_VALUES = "charts/thanos/alert-graphs.values.yaml"
THANOS_NAMESPACE = "cattle-monitoring-system"
THANOS_CRON_JOBS = ("thanos-cascade", "thanos-hour-inventory")


def render(release: str, chart: str, values: str, namespace: str) -> list[Node]:
    """Render one chart through its public Helm interface without cluster access."""
    result = subprocess.run(
        [
            "helm",
            "template",
            release,
            chart,
            "--namespace",
            namespace,
            "--kube-version",
            KUBE_VERSION,
            "-f",
            values,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [cast("Node", item) for item in yaml.safe_load_all(result.stdout) if item]


def by_kind(objects: list[Node], kind: str) -> dict[str, Node]:
    """Index rendered objects of one kind by their metadata name."""
    return {obj["metadata"]["name"]: obj for obj in objects if obj["kind"] == kind}


def test_every_standalone_job_expires_after_finishing() -> None:
    """No standalone Job may leave its finished object and Pods behind."""
    for release, chart, values, namespace, expected in ONE_SHOT_RELEASES:
        jobs = by_kind(render(release, chart, values, namespace), "Job")
        assert tuple(sorted(jobs)) == tuple(sorted(expected)), release
        for name, job in jobs.items():
            assert job["spec"]["ttlSecondsAfterFinished"] == ONE_SHOT_TTL_SECONDS, name


def test_cronjob_managed_jobs_use_history_limits_instead_of_ttl() -> None:
    """CronJob-owned Jobs are collected by history limits, so they must not set a TTL."""
    cron_jobs = by_kind(render("thanos", THANOS_CHART, THANOS_VALUES, THANOS_NAMESPACE), "CronJob")
    assert tuple(sorted(cron_jobs)) == THANOS_CRON_JOBS
    for name, cron_job in cron_jobs.items():
        job_template = cron_job["spec"]["jobTemplate"]["spec"]
        # A TTL on the job template would race the history limits and remove
        # failed Jobs the operator still needs to read; kube-linter flags that
        # case separately from the standalone one.
        assert "ttlSecondsAfterFinished" not in job_template, name
        assert cron_job["spec"]["successfulJobsHistoryLimit"] >= 1, name
        assert cron_job["spec"]["failedJobsHistoryLimit"] >= 1, name
