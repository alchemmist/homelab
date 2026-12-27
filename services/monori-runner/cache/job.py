"""Render a credential-free, single-use cache builder Job from the ARC template."""

import argparse
import sys
from pathlib import Path

import yaml

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("client", choices=["npm", "cargo", "uv"])
client = parser.parse_args().client
here = Path(__file__).resolve().parent
app = here.parents[2] / "deploy/argocd/apps/arc-monori.yaml"
template = yaml.safe_load(app.read_text())["spec"]["source"]["helm"]["valuesObject"]["template"]
spec = template["spec"]
spec.update(nodeSelector={"kubernetes.io/hostname": "socrat-5"}, restartPolicy="Never")
spec.pop("topologySpreadConstraints")
spec["volumes"].append({"name": "archives", "persistentVolumeClaim": {"claimName": "monori-cache"}})
runner = spec["containers"][0]
runner["env"] = [{"name": "RUNNER_TOOL_CACHE", "value": "/tools"}]
runner["resources"] = {
    "requests": {"cpu": "100m", "memory": "128Mi", "ephemeral-storage": "512Mi"},
    "limits": {"cpu": "1", "memory": "1Gi", "ephemeral-storage": "3Gi"},
}
runner["command"] = [
    "/bin/bash",
    "-c",
    (here / "build.sh").read_text(),
    "build",
    client,
]
runner["volumeMounts"].append({"name": "archives", "mountPath": "/archives"})
job = {
    "apiVersion": "batch/v1",
    "kind": "Job",
    "metadata": {"generateName": f"monori-seed-{client}-", "namespace": "arc-runners"},
    "spec": {
        "ttlSecondsAfterFinished": 1800,
        "backoffLimit": 0,
        "activeDeadlineSeconds": 720,
        "template": template,
    },
}
yaml.safe_dump(job, stream=sys.stdout)
