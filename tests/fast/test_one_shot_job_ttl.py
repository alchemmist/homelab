"""Offline render contracts for one-shot Job collection in the platform charts.

kube-linter flags every standalone Job whose finished Job object and Pods stay
in the API forever (job-ttl-seconds-after-finished). Each chart below renders
that Job from its own values, so the contract is checked on the rendered
interface instead of on template text. The TTL is the cluster-side collection
path and it bounds how long a failed one-shot run stays diagnosable.

The last check drives the gate's own kube-linter call so the rule cannot stop
being enforced without a test failing.

``ONE_SHOT_TTL_SECONDS`` is how long a finished one-shot Job stays readable
before the control plane collects it: one hour covers a human-sized response
to a failed run while still guaranteeing that nothing accumulates
indefinitely. ``RULE`` is the gate rule this file exists to keep enforced.
Each ``ONE_SHOT_RELEASES`` row is (release, chart, repo-relative values file,
namespace, Jobs that must expire). Recurring thanos work belongs to
CronJobs, which collect their own Jobs, so the ``THANOS_*`` constants render
that chart for the CronJob contract.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import cast

import pytest
import yaml

from ci.quality import charts

ROOT = Path(__file__).resolve().parents[2]

ONE_SHOT_TTL_SECONDS = 3600

RULE = "kube-linter-job-ttl-seconds-after-finished"
KUBE_VERSION = "1.36.0"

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
        (),
    ),
)

THANOS_CHART = "charts/thanos"
THANOS_VALUES = "charts/thanos/alert-graphs.values.yaml"
THANOS_NAMESPACE = "cattle-monitoring-system"
THANOS_CRON_JOBS = ("thanos-cascade", "thanos-hour-inventory")


def plain(value: object) -> str:
    """Return the assert-verified string view of one parsed YAML value."""
    assert isinstance(value, str)
    return value


def whole(value: object) -> int:
    """Return the assert-verified integer view of one parsed YAML value."""
    assert isinstance(value, int)
    assert not isinstance(value, bool)
    return value


def mapping(value: object) -> dict[str, object]:
    """Return the assert-verified mapping view of one parsed YAML value."""
    assert isinstance(value, dict)
    result: dict[str, object] = value
    return result


def path(document: dict[str, object], *keys: str) -> dict[str, object]:
    """Walk nested mappings of a parsed document and return the final mapping."""
    value: object = document
    for key in keys:
        value = mapping(value)[key]
    return mapping(value)


def render(release: str, chart: str, values: str, namespace: str) -> list[dict[str, object]]:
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
    return [mapping(item) for item in yaml.safe_load_all(result.stdout) if item]


def by_kind(objects: list[dict[str, object]], kind: str) -> dict[str, dict[str, object]]:
    """Index rendered objects of one kind by their metadata name.

    Indexing by name only holds while names are unique per kind, which is what
    the contract below is about; see the duplicate-name guard.
    """
    return {plain(mapping(obj["metadata"])["name"]): obj for obj in objects if obj["kind"] == kind}


def distinct_names(objects: list[dict[str, object]], kind: str) -> list[str]:
    """Every name of one rendered kind, kept in render order with duplicates."""
    return [plain(mapping(obj["metadata"])["name"]) for obj in objects if obj["kind"] == kind]


def test_every_standalone_job_expires_after_finishing() -> None:
    """No standalone Job may leave its finished object and Pods behind.

    ``by_kind`` would silently overwrite a repeated name, so the exact-set
    assertion could still pass while a Job goes unchecked; uniqueness is
    pinned first so a name collision fails loudly here.
    """
    for release, chart, values, namespace, expected in ONE_SHOT_RELEASES:
        objects = render(release, chart, values, namespace)
        names = distinct_names(objects, "Job")
        assert len(names) == len(set(names)), (release, names)
        jobs = by_kind(objects, "Job")
        assert tuple(sorted(jobs)) == tuple(sorted(expected)), release
        for name, job in jobs.items():
            assert whole(path(job, "spec")["ttlSecondsAfterFinished"]) == ONE_SHOT_TTL_SECONDS, name


def test_warm_claims_survive_rehearsal_retirement() -> None:
    """Keep the retained volumes independent of the retired one-shot writers."""
    objects = render("thanos", THANOS_CHART, THANOS_VALUES, THANOS_NAMESPACE)
    claims = by_kind(objects, "PersistentVolumeClaim")
    for node, storage_class, size in (
        ("s1", "rustfs-retain", "80Gi"),
        ("s5", "local-hdd", "300Gi"),
    ):
        claim = claims[f"thanos-warm-{node}-candidate"]
        options = path(claim, "metadata", "annotations")["argocd.argoproj.io/sync-options"]
        assert options == "Prune=false,Delete=false"
        assert path(claim, "spec")["storageClassName"] == storage_class
        assert path(claim, "spec", "resources", "requests")["storage"] == size
    api = by_kind(objects, "Deployment")["thanos-warm-api"]
    volumes = path(api, "spec", "template", "spec")["volumes"]
    assert isinstance(volumes, list)
    source = {"claimName": "thanos-warm-s1-candidate"}
    assert {"name": "data", "persistentVolumeClaim": source} in volumes


def test_cronjob_managed_jobs_use_history_limits_instead_of_ttl() -> None:
    """CronJob-owned Jobs are collected by history limits, so they must not set a TTL.

    A TTL on the job template would race the history limits and remove failed
    Jobs the operator still needs to read; kube-linter flags that case
    separately from the standalone one.
    """
    cron_jobs = by_kind(render("thanos", THANOS_CHART, THANOS_VALUES, THANOS_NAMESPACE), "CronJob")
    assert tuple(sorted(cron_jobs)) == THANOS_CRON_JOBS
    for name, cron_job in cron_jobs.items():
        job_template = path(cron_job, "spec", "jobTemplate", "spec")
        assert "ttlSecondsAfterFinished" not in job_template, name
        spec = mapping(cron_job["spec"])
        assert whole(spec["successfulJobsHistoryLimit"]) >= 1, name
        assert whole(spec["failedJobsHistoryLimit"]) >= 1, name


def standalone_job(name: str, *, with_ttl: bool) -> dict[str, object]:
    """Minimal standalone Job, with or without the collection TTL."""
    job_spec: dict[str, object] = {
        "template": {
            "spec": {
                "restartPolicy": "Never",
                "containers": [{"name": "work", "image": "bash:5.2"}],
            }
        }
    }
    if with_ttl:
        job_spec["ttlSecondsAfterFinished"] = ONE_SHOT_TTL_SECONDS
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": "quality-contract"},
        "spec": job_spec,
    }


def test_the_gate_still_flags_a_standalone_job_without_a_ttl() -> None:
    """The rule is live, so a future edit cannot drop these findings silently.

    The render contracts above assert what the charts produce; they would keep
    passing if kube-linter stopped reporting this rule at all. Driving the same
    gate call with a Job that lacks the TTL proves the rule is still enforced.
    """
    if shutil.which("kube-linter") is None:
        pytest.skip("kube-linter is not installed")
    target = cast(
        "charts.RenderTarget",
        {
            "id": "quality-contract-one-shot-job",
            "source": "tests/fast/test_one_shot_job_ttl.py",
            "chart": ROOT / "charts" / "thanos",
            "namespace": "quality-contract",
            "release": "quality-contract",
            "values": [],
            "parameters": [],
        },
    )
    findings = charts.kube_lint(target, [standalone_job("missing-ttl", with_ttl=False)])
    reported = [item["ruleId"] for item in findings]
    assert RULE in reported, reported

    guarded = charts.kube_lint(target, [standalone_job("guarded", with_ttl=True)])
    assert RULE not in {item["ruleId"] for item in guarded}
