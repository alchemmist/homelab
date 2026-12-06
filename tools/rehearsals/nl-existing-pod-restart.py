"""Prove why Pod CREATE admission alone cannot fence a previously admitted writer."""

import json
import runpy
import subprocess
import time
from pathlib import Path

REMOTE = ["limactl", "shell", "ingress-cni-evening", "--", "sudo", "-n"]
K = [
    *REMOTE,
    "k3s",
    "kubectl",
    "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
    "--request-timeout=8s",
]
NS = "writer-restart-proof"
POLICY = (
    Path(__file__).resolve().parents[2]
    / "tools/rehearsals/fixtures/nl-rendered-writer-policy.yaml"
)


def call(*args, body=None):
    return subprocess.check_output([*K, *args], input=body, text=True, timeout=70)


def pod():
    return json.loads(call("-n", NS, "get", "pod", "legacy", "-o", "json"))


def ready():
    call("-n", NS, "wait", "--for=condition=Ready", "pod/legacy", "--timeout=60s")
    return pod()


if __name__ == "__main__":
    assert (
        subprocess.check_output([*REMOTE, "hostname"], text=True).strip()
        == "lima-ingress-cni-evening"
    )
    manifest = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "legacy", "namespace": NS},
        "spec": {
            "automountServiceAccountToken": False,
            "containers": [
                {
                    "name": "primary",
                    "image": "ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b",
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["/app/x-ui"],
                    "workingDir": "/app",
                    "volumeMounts": [{"name": "db", "mountPath": "/etc/x-ui"}],
                }
            ],
            "volumes": [
                {
                    "name": "db",
                    "hostPath": {
                        "path": "/srv/x-ui-lab/db/restart-proof",
                        "type": "DirectoryOrCreate",
                    },
                }
            ],
        },
    }
    assert (
        subprocess.run(
            [*REMOTE, "test", "!", "-e", "/srv/x-ui-lab/db/restart-proof"]
        ).returncode
        == 0
    )
    call("create", "ns", NS)
    policy_created = False
    call("-n", NS, "wait", "--for=create", "serviceaccount/default", "--timeout=30s")
    try:
        call("create", "-f", "-", body=json.dumps(manifest))
        before = ready()
        old = before["status"]["containerStatuses"][0]["containerID"]
        uid = before["metadata"]["uid"]
        call("create", "-f", "-", body=POLICY.read_text())
        policy_created = True
        manifest["metadata"]["name"] = "replacement"
        for _ in range(30):
            result = subprocess.run(
                [*K, "create", "--dry-run=server", "-f", "-"],
                input=json.dumps(manifest),
                text=True,
                capture_output=True,
                timeout=12,
            )
            if (
                result.returncode
                and "nl-writer-mount-requires-reviewed-gate" in result.stderr
            ):
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("replacement did not receive expected admission refusal")
        # Stop exactly the sampled synthetic container, not the sandbox or node.
        assert pod()["metadata"]["uid"] == uid and old.startswith("containerd://")
        subprocess.run(
            [*REMOTE, "k3s", "crictl", "stop", old.split("://", 1)[1]],
            check=True,
            timeout=40,
            stdout=subprocess.DEVNULL,
        )
        for _ in range(60):
            after = pod()
            status = after["status"]["containerStatuses"][0]
            assert after["metadata"]["uid"] == uid
            if (
                status.get("ready")
                and status["containerID"] != old
                and status["restartCount"] > 0
            ):
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("existing Pod did not restart")
        call(
            "-n",
            NS,
            "exec",
            "legacy",
            "--",
            "sh",
            "-ec",
            "test -s /etc/x-ui/x-ui.db && test /proc/1/exe -ef /app/x-ui",
        )
        print(
            "New Pod denied; same Pod UID restarted real ungated x-ui with a different container ID and the synthetic database."
        )
        # Retire the Pod itself; container exit alone was explicitly insufficient.
        call("-n", NS, "delete", "pod", "legacy", "--wait=true")
        verify = runpy.run_path(
            str(POLICY.parents[3] / "tools/watchdog/runtime/writer_retirement.py")
        )["verify_window"]

        def sample():
            return json.loads(call("get", "--raw", "/api/v1/pods")), json.loads(
                subprocess.check_output(
                    [*REMOTE, "k3s", "crictl", "ps", "-o", "json"],
                    text=True,
                    timeout=12,
                )
            )

        def denied():
            result = subprocess.run(
                [*K, "create", "--dry-run=server", "-f", "-"],
                input=json.dumps(manifest),
                text=True,
                capture_output=True,
                timeout=12,
            )
            if (
                not result.returncode
                or "nl-writer-mount-requires-reviewed-gate" not in result.stderr
            ):
                raise RuntimeError("Stale Pod denial not confirmed")

        def check_idle():
            subprocess.run(
                [
                    *REMOTE,
                    "python3",
                    "-I",
                    "-c",
                    "import runpy;runpy.run_path('/run/writer-controller.py')['Watchdog']({'databases':['/srv/x-ui-lab/db/restart-proof/x-ui.db']}).verify_database_idle()",
                ],
                check=True,
                timeout=12,
            )

        lock = "/var/tmp/real-writer.snNve0nj/lock"

        def lock_identity():
            return subprocess.check_output(
                [*REMOTE, "stat", "-c", "%d:%i:%F:%u:%a:%h", lock], text=True
            ).strip()

        pinned = lock_identity()

        def check_lock():
            if lock_identity() != pinned:
                raise RuntimeError("Writer interlock changed")

        verify(uid, sample, denied, check_idle, check_lock)
        print(
            "Pod deletion acknowledged; no running CRI container for retired UID; stale recreation still denied."
        )
    finally:
        call("delete", "ns", NS, "--wait=true")
        if policy_created:
            call("delete", "-f", "-", body=POLICY.read_text())
        subprocess.run(
            [*REMOTE, "rm", "-rf", "--", "/srv/x-ui-lab/db/restart-proof"], check=True
        )
