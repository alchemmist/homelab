"""The prepared raw compactor cannot start as part of the placement change."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_fence_preserves_bucket_and_uses_dedicated_workspace() -> None:
    """Only an explicit activation may open this single-writer gate."""
    for overrides, replicas in (([], 0), (["--set", "workshopHold=false"], 1)):
        raw = subprocess.check_output(
            [
                "helm",
                "template",
                "thanos",
                str(ROOT / "charts/thanos"),
                "-n",
                "cattle-monitoring-system",
                *overrides,
            ],
            text=True,
        )
        docs = {(o["kind"], o["metadata"]["name"]): o for o in yaml.safe_load_all(raw) if o}
        spec = docs["Deployment", "thanos-compactor"]["spec"]
        pod = spec["template"]["spec"]
        assert spec["replicas"] == replicas and spec["strategy"] == {"type": "Recreate"}
        assert pod["nodeSelector"]["kubernetes.io/hostname"] == "socrat-5"
        volumes = {v["name"]: v for v in pod["volumes"]}
        claim = volumes["work"]["persistentVolumeClaim"]["claimName"]
        assert (
            claim == "thanos-compactor-s5-work"
            and docs["PersistentVolumeClaim", claim]["spec"]["storageClassName"] == "local-hdd"
        )
        assert volumes["objstore"]["secret"]["secretName"] == "thanos-warm-compactor"
        assert "--delete-delay=48h" in pod["containers"][0]["args"]
