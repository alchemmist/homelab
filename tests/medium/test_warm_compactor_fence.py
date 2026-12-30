"""Exactly one warm writer may use the clean retained workspace."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_fence_preserves_bucket_and_uses_dedicated_workspace() -> None:
    """Retain the explicit fence for future recovery without moving the writer."""
    for hold, replicas in (("false", 1), ("true", 0)):
        raw = subprocess.check_output(
            [
                "helm",
                "template",
                "thanos",
                str(ROOT / "charts/thanos"),
                "-n",
                "cattle-monitoring-system",
                "--set",
                f"workshopHold={hold}",
                "--set=warmColdMove=source",
            ],
            text=True,
        )
        docs = {(o["kind"], o["metadata"]["name"]): o for o in yaml.safe_load_all(raw) if o}
        spec = docs["Deployment", "thanos-compactor"]["spec"]
        pod = spec["template"]["spec"]
        assert spec["replicas"] == replicas
        assert spec["strategy"] == {"type": "Recreate"}
        assert pod["nodeSelector"]["kubernetes.io/hostname"] == "socrat-5"
        volumes = {v["name"]: v for v in pod["volumes"]}
        claim = volumes["work"]["persistentVolumeClaim"]["claimName"]
        assert claim == "thanos-compactor-s5-work"
        assert docs["PersistentVolumeClaim", claim]["spec"]["storageClassName"] == "local-hdd"
        assert volumes["objstore"]["secret"]["secretName"] == "thanos-warm-compactor"
        assert "--delete-delay=48h" in pod["containers"][0]["args"]
