"""Constrain each cold-move phase to an exact diff against the serving chart."""

import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts/thanos"


def render(*settings: str) -> subprocess.CompletedProcess[str]:
    """Use the production release, namespace and overlay without contacting a cluster."""
    return subprocess.run(
        [
            "helm",
            "template",
            "thanos",
            str(CHART),
            "-n",
            "cattle-monitoring-system",
            "-f",
            str(CHART / "alert-graphs.values.yaml"),
            *[f"--set={item}" for item in settings],
        ],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("phase", ["prepare", "drain", "offline"])
def test_only_expected_maintenance_changes(phase: str) -> None:
    source = render("warmColdMove=source")
    source.check_returncode()
    proposed = render(f"warmColdMove={phase}")
    proposed.check_returncode()
    docs = [obj for obj in yaml.safe_load_all(proposed.stdout) if obj]
    (claim,) = [
        obj
        for obj in docs
        if obj["kind"] == "PersistentVolumeClaim"
        and obj["metadata"]["name"] == "thanos-warm-s5-cold-v1"
    ]
    assert (
        claim["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        == "Prune=false,Delete=false"
    )
    assert claim["spec"] == {
        "storageClassName": "local-hdd",
        "accessModes": ["ReadWriteOnce"],
        "resources": {"requests": {"storage": "300Gi"}},
    }
    docs.remove(claim)
    resources = {
        (obj["kind"], obj["metadata"]["name"]): obj["spec"] for obj in docs if "spec" in obj
    }
    assert resources["Deployment", "thanos-compactor"]["replicas"] == 0
    if phase in {"drain", "offline"}:
        for name in ("thanos-hour-inventory", "thanos-cascade"):
            assert resources["CronJob", name].pop("suspend") is True
    if phase == "offline":
        api = resources["Deployment", "thanos-warm-api"]
        assert api["replicas"] == 0
        api["replicas"] = 1
    assert docs == [obj for obj in yaml.safe_load_all(source.stdout) if obj]


@pytest.mark.parametrize(
    "bad", ["workshopHold=false", "warmCascade=false", "fivePhase=local", "warmColdMove=target"]
)
def test_unsafe_maintenance_combination_fails(bad: str) -> None:
    result = render("warmColdMove=offline", bad)
    assert result.returncode != 0
    assert "cold move requires" in result.stderr or "invalid warmColdMove" in result.stderr
