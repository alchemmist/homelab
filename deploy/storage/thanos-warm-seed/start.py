"""Start an additive TLS seed; no production bucket settings or retention mutations."""

import json
import secrets
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import NotRequired, TypedDict

D = Path(__file__).parent
MAX_FILE_BYTES = 5 * 2**30
HEADROOM_BYTES = 50 * 2**30
NS = "cattle-monitoring-system"
P = "python@sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2"
NAME = "warm-raw-seed-" + secrets.token_hex(4)
SEC = {
    "allowPrivilegeEscalation": False,
    "readOnlyRootFilesystem": True,
    "capabilities": {"drop": ["ALL"]},
}
BASE = {
    "automountServiceAccountToken": False,
    "restartPolicy": "Never",
    "securityContext": {
        "runAsNonRoot": True,
        "runAsUser": 1000,
        "runAsGroup": 2000,
        "seccompProfile": {"type": "RuntimeDefault"},
    },
}
RES = {
    "requests": {"cpu": "50m", "memory": "32Mi"},
    "limits": {"cpu": "1", "memory": "128Mi"},
}


class ResourceMetadata(TypedDict):
    """Identity fields assigned to a persisted Kubernetes resource."""

    name: str
    uid: str


class Resource(TypedDict):
    """Fields the seed needs from a kubectl JSON response."""

    metadata: ResourceMetadata


class JobCondition(TypedDict):
    """One terminal job condition the seed checks before running."""

    type: str
    status: str


class JobStatus(TypedDict, total=False):
    """Reported job success and terminal conditions, if any."""

    succeeded: int
    conditions: list[JobCondition]


class SeedJob(Resource):
    """A listed Job may not have reported status yet."""

    status: NotRequired[JobStatus | None]


def kube(*args: str, data: str | None = None) -> str:
    """Run one reviewed kubectl call and require it to exit zero.

    Errors carry no capability paths.
    """
    p = subprocess.run(
        ["kubectl", "--context=Socrat", "-n", NS, *args],
        input=data,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if p.returncode:
        raise RuntimeError("kubectl failed: " + str(args[:2]))
    return p.stdout


def create(kind: str, body: Mapping[str, object], name: str = NAME, api: str = "v1") -> Resource:
    """Create one reviewed Kubernetes object and return its identity."""
    created: Resource = json.loads(
        kube(
            "create",
            "-f",
            "-",
            "-o",
            "json",
            data=json.dumps({"apiVersion": api, "kind": kind, "metadata": {"name": name}, **body}),
        )
    )
    return created


INVENTORY = """
import json,re
from pathlib import Path
p=Path('/host/var/lib/socrat-thanos');blocks=[]
for d in sorted(p.iterdir()):
 if not re.fullmatch(r'[0-9A-HJKMNP-TV-Z]{26}',d.name) or not (d/'meta.json').is_file() or (d/'deletion-mark.json').exists():continue
 m=json.loads((d/'meta.json').read_text());assert m['ulid']==d.name
 files=[]
 for f in sorted(d.rglob('*'),key=lambda f:(f.name=='meta.json',str(f))):
  assert not f.is_symlink()
  if f.is_file():files.append([str(f.relative_to(p)),f.stat().st_size])
 blocks.append((sum(n for _,n in files),files))
print(json.dumps([f for _,files in sorted(blocks) for f in files]))
"""


def _require_seed_idle(jobs: list[SeedJob]) -> None:
    """Refuse to run while any earlier seed job is still in flight."""
    if any(
        not any(
            c["type"] in ("Complete", "Failed") and c["status"] == "True"
            for c in (j.get("status") or {}).get("conditions", [])
        )
        for j in jobs
    ):
        msg = "another seed in flight"
        raise RuntimeError(msg)


def _delta_selection(
    jobs: list[SeedJob], files: list[tuple[str, int]]
) -> list[tuple[str, int]] | None:
    """Keep only blocks unconfirmed by earlier verified seed jobs."""
    import re

    from delta import remote_objects

    objects = remote_objects()
    verified = set()
    for j in jobs:
        if not (j.get("status") or {}).get("succeeded"):
            continue
        log = kube("logs", "job/" + j["metadata"]["name"])
        if not re.search(
            r"^all files verified .*sha256\(manifest\) [a-f0-9]{64}$", log, re.MULTILINE
        ):
            continue
        verified.update(
            re.findall(r"^verified block ([0-9A-Z]{26}) cumulative bytes", log, re.MULTILINE)
        )
    if any(k in objects and objects[k] != n for k, n in files):
        msg = "size mismatch; review required"
        raise RuntimeError(msg)
    needed = {
        k.split("/")[0] for k, n in files if k not in objects or k.split("/")[0] not in verified
    }
    selected = [(k, n) for k, n in files if k.split("/")[0] in needed]
    if not selected:
        print("No unconfirmed active blocks at this observation")
        return None
    return selected


def _require_warm_capacity(files: list[tuple[str, int]], size: int) -> None:
    """Require the single reviewed backend node and the free-space headroom."""
    backend = json.loads(kube("get", "pod", "-l", "app=thanos-warm-api", "-o", "json"))["items"]
    if len(backend) != 1:
        msg = "expected exactly one thanos warm api pod"
        raise RuntimeError(msg)
    if backend[0]["spec"]["nodeName"] != "socrat-1":
        msg = "thanos warm api pod not on the reviewed node"
        raise RuntimeError(msg)
    free = (
        int(
            kube(
                "exec",
                backend[0]["metadata"]["name"],
                "-c",
                "rustfs",
                "--",
                "sh",
                "-ec",
                "df -Pk /data | awk 'END{print $4}'",
            )
        )
        * 1024
    )
    if free - size <= HEADROOM_BYTES:
        msg = "insufficient headroom"
        raise RuntimeError(msg)
    del files


def _signed_caps(files: list[tuple[str, int]]) -> str:
    """Run the reviewed signer pod and capture its cap list."""
    signer = NAME + "-sign"
    create(
        "Pod",
        {
            "spec": {
                **BASE,
                "activeDeadlineSeconds": 180,
                "nodeSelector": {"kubernetes.io/hostname": "socrat-1"},
                "containers": [
                    {
                        "name": "sign",
                        "image": P,
                        "command": ["python3", "-Bc", "import time;time.sleep(150)"],
                        "env": [
                            {
                                "name": k.upper(),
                                "valueFrom": {
                                    "secretKeyRef": {
                                        "name": "thanos-warm-root",
                                        "key": k,
                                    }
                                },
                            }
                            for k in ["access", "secret"]
                        ],
                        "securityContext": SEC,
                        "resources": RES,
                    }
                ],
            }
        },
        signer,
    )
    try:
        kube("wait", "--for=condition=Ready", "pod/" + signer, "--timeout=60s")
        caps = kube(
            "exec",
            "-i",
            signer,
            "--",
            "python3",
            "-Bc",
            (D / "sign.py").read_text(),
            data=json.dumps(files),
        )
        if set(json.loads(caps)) != {k for k, _ in files}:
            msg = "signed caps differ from the observed file set"
            raise RuntimeError(msg)
    finally:
        kube("delete", "pod", signer, "--wait=false")
    return caps


def main() -> None:
    """Start the additive TLS seed hand-off."""
    delta = sys.argv[1:] == ["--run", "--delta"]
    marks = sys.argv[1:] == ["--run", "--source-compaction-marks"]
    if not delta and not marks and sys.argv[1:] != ["--run"]:
        sys.exit("use --run explicitly")
    jobs: list[SeedJob] = json.loads(
        kube("get", "jobs", "-l", "thanos-warm-client=seed", "-o", "json")
    )["items"]
    _require_seed_idle(jobs)
    pods = json.loads(
        kube(
            "get",
            "pods",
            "-l",
            "app=thanos-disk",
            "--field-selector=spec.nodeName=socrat-0,status.phase=Running",
            "-o",
            "json",
        )
    )["items"]
    if len(pods) != 1:
        msg = "expected exactly one running thanos-disk pod"
        raise RuntimeError(msg)
    files = json.loads(kube("exec", pods[0]["metadata"]["name"], "--", "python3", "-c", INVENTORY))
    if marks:
        from markers import batch

        files = batch(jobs)
        if not files:
            return
    if delta:
        selected = _delta_selection(jobs, files)
        if selected is None:
            return
        files = selected
    if not files:
        msg = "no block files to seed"
        raise RuntimeError(msg)
    if max(int(str(n)) for _, n in files) >= MAX_FILE_BYTES:
        msg = "block file exceeds the reviewed single-file cap"
        raise RuntimeError(msg)
    size = sum(n for _, n in files)
    _require_warm_capacity(files, size)
    caps = _signed_caps(files)
    mounts = [
        {"name": "source", "mountPath": "/source", "readOnly": True},
        {"name": "caps", "mountPath": "/caps", "readOnly": True},
        {"name": "trust", "mountPath": "/trust", "readOnly": True},
    ]
    labels = {"thanos-warm-client": "seed"}
    job = create(
        "Job",
        {
            "metadata": {"name": NAME, "labels": labels},
            "spec": {
                "ttlSecondsAfterFinished": 86400,
                "backoffLimit": 0,
                "activeDeadlineSeconds": 10800,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        **BASE,
                        "nodeSelector": {"kubernetes.io/hostname": "socrat-0"},
                        "containers": [
                            {
                                "name": "copy",
                                "image": P,
                                "command": [
                                    "python3",
                                    "-Bc",
                                    (D / "worker.py").read_text(),
                                ],
                                "volumeMounts": mounts,
                                "securityContext": SEC,
                                "resources": RES,
                            }
                        ],
                        "volumes": [
                            {
                                "name": "source",
                                "hostPath": {
                                    "path": "/var/lib/socrat-thanos",
                                    "type": "Directory",
                                },
                            },
                            {
                                "name": "trust",
                                "secret": {
                                    "secretName": "thanos-warm-api-tls",
                                    "items": [{"key": "ca.crt", "path": "ca.crt"}],
                                },
                            },
                            {"name": "caps", "secret": {"secretName": NAME}},
                        ],
                    },
                },
            },
        },
        api="batch/v1",
    )
    create(
        "Secret",
        {
            "metadata": {
                "name": NAME,
                "ownerReferences": [
                    {
                        "apiVersion": "batch/v1",
                        "kind": "Job",
                        "name": NAME,
                        "uid": job["metadata"]["uid"],
                    }
                ],
            },
            "immutable": True,
            "stringData": {"keys.json": caps},
        },
    )
    print(NAME, len(files), "files", size, "bytes", flush=True)


if __name__ == "__main__":
    main()
