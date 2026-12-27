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


@pytest.mark.parametrize("phase", ["stage-s5", "start-s5", "serve-s5"])
def test_destination_requires_restore_evidence(phase: str) -> None:
    for value in ("", "0" * 64, "a" * 63, "A" * 64, "bad"):
        result = render(f"warmColdMove={phase}", f"warmColdRestoreReceiptSHA256={value}")
        assert result.returncode != 0
        assert "S5 requires" in result.stderr
    for setting in ("workshopHold=false", "warmCascade=false", "fivePhase=local"):
        result = render(
            f"warmColdMove={phase}", f"warmColdRestoreReceiptSHA256={'b' * 64}", setting
        )
        assert result.returncode != 0
        assert "cold move requires" in result.stderr


@pytest.mark.parametrize("phase", ["source", "prepare", "drain", "offline"])
def test_reject_implicit_rollback(phase: str) -> None:
    result = render(f"warmColdMove={phase}", f"warmColdRestoreReceiptSHA256={'c' * 64}")
    assert result.returncode != 0
    assert "source phases cannot carry" in result.stderr


@pytest.mark.parametrize(
    ("phase", "reference"),
    [("stage-s5", "offline"), ("start-s5", "drain"), ("serve-s5", "prepare")],
)
def test_only_switch_node_claim_and_start_guard(phase: str, reference: str) -> None:
    receipt = "ca" * 32
    candidate = render(f"warmColdMove={phase}", f"warmColdRestoreReceiptSHA256={receipt}")
    candidate.check_returncode()
    current = render(f"warmColdMove={reference}")
    current.check_returncode()
    actual = list(yaml.safe_load_all(candidate.stdout))
    expected = list(yaml.safe_load_all(current.stdout))

    before, after = (
        next(
            d["spec"]["template"]["spec"]
            for d in docs
            if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "thanos-warm-api"
        )
        for docs in (expected, actual)
    )
    before["nodeSelector"]["kubernetes.io/hostname"] = "socrat-5"
    data = next(v for v in before["volumes"] if v["name"] == "data")
    data["persistentVolumeClaim"]["claimName"] = "thanos-warm-s5-cold-v1"
    (init,) = before["initContainers"]
    (check,) = after["initContainers"]
    shell, options, script = check["command"]
    assert (shell, options) == ("/bin/sh", "-ec")
    assert "mkdir" not in script
    assert receipt in script and "sha256sum -c -" in script
    assert "2065:10001:10001" in script and "10001:10001:600:1" in script
    assert "test -s .rustfs.sys/format.json" in script
    assert "find thanos-workshop" in script
    init["volumeMounts"][0]["readOnly"] = True
    init["command"] = check["command"]
    assert actual == expected
