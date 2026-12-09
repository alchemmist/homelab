#!/usr/bin/env python3
"""Prove why Pod CREATE admission alone cannot fence a previously admitted writer.

Stop exactly the sampled synthetic container, never the
sandbox or node; retire the Pod itself, because container
exit alone was explicitly insufficient.
"""

import json
import runpy
import subprocess
import time
from pathlib import Path
from typing import cast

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
    Path(__file__).resolve().parents[2] / "tools/rehearsals/fixtures/nl-rendered-writer-policy.yaml"
)


def obj(value: object) -> "dict[str, object]":
    """Narrow one decoded JSON object field of the rehearsal evidence."""
    return cast("dict[str, object]", value)


def arr(value: object) -> "list[object]":
    """Narrow one decoded JSON array field of the rehearsal evidence."""
    return cast("list[object]", value)


def text(value: object) -> str:
    """Narrow one decoded JSON string field of the rehearsal evidence."""
    return cast("str", value)


def call(*args: str, body: "str | None" = None) -> str:
    """Run one fixed reviewed kubectl operand set inside the lima VM."""
    return subprocess.check_output([*K, *args], input=body, text=True, timeout=70)


def pod() -> "dict[str, object]":
    """Decode the full JSON of the one legacy Pod under rehearsal."""
    return obj(json.loads(call("-n", NS, "get", "pod", "legacy", "-o", "json")))


def ready() -> "dict[str, object]":
    """Wait for Ready, then re-read the full Pod JSON."""
    call("-n", NS, "wait", "--for=condition=Ready", "pod/legacy", "--timeout=60s")
    return pod()


if __name__ == "__main__":
    assert (
        subprocess.check_output([*REMOTE, "hostname"], text=True).strip()
        == "lima-ingress-cni-evening"
    )
    manifest: "dict[str, object]" = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "legacy", "namespace": NS},
        "spec": {
            "automountServiceAccountToken": False,
            "containers": [
                {
                    "name": "primary",
                    "image": (
                        "ghcr.io/mhsanaei/3x-ui"
                        "@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294"
                        "952f6665dad32e5b"
                    ),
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
            [*REMOTE, "test", "!", "-e", "/srv/x-ui-lab/db/restart-proof"], check=False
        ).returncode
        == 0
    )
    call("create", "ns", NS)
    policy_created = False
    call("-n", NS, "wait", "--for=create", "serviceaccount/default", "--timeout=30s")
    try:
        call("create", "-f", "-", body=json.dumps(manifest))
        before = ready()
        old = text(obj(arr(obj(before["status"])["containerStatuses"])[0])["containerID"])
        uid = text(obj(before["metadata"])["uid"])
        call("create", "-f", "-", body=POLICY.read_text())
        policy_created = True
        obj(manifest["metadata"])["name"] = "replacement"
        for _ in range(30):
            result = subprocess.run(
                [*K, "create", "--dry-run=server", "-f", "-"],
                input=json.dumps(manifest),
                text=True,
                capture_output=True,
                timeout=12,
                check=False,
            )
            if result.returncode and "nl-writer-mount-requires-reviewed-gate" in result.stderr:
                break
            time.sleep(0.25)
        else:
            msg = "replacement did not receive expected admission refusal"
            raise RuntimeError(msg)
        # Stop exactly the sampled synthetic container, not the sandbox or node.
        assert text(obj(pod()["metadata"])["uid"]) == uid and old.startswith("containerd://")
        subprocess.run(
            [*REMOTE, "k3s", "crictl", "stop", old.split("://", 1)[1]],
            check=True,
            timeout=40,
            stdout=subprocess.DEVNULL,
        )
        for _ in range(60):
            after = pod()
            status = obj(arr(obj(after["status"])["containerStatuses"])[0])
            assert text(obj(after["metadata"])["uid"]) == uid
            if (
                status.get("ready") is True
                and text(status["containerID"]) != old
                and cast("int", status["restartCount"]) > 0
            ):
                break
            time.sleep(0.5)
        else:
            msg = "existing Pod did not restart"
            raise RuntimeError(msg)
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
            "New Pod denied; same Pod UID restarted real ungated x-ui with a different "
            "container ID and the synthetic database."
        )
        call("-n", NS, "delete", "pod", "legacy", "--wait=true")
        verify = runpy.run_path(
            str(POLICY.parents[3] / "tools/watchdog/runtime/writer_retirement.py")
        )["verify_window"]

        def sample() -> "tuple[dict[str, object], dict[str, object]]":
            """Return the raw pods manifest and the CRI container table."""
            return (
                obj(json.loads(call("get", "--raw", "/api/v1/pods"))),
                obj(
                    json.loads(
                        subprocess.check_output(
                            [*REMOTE, "k3s", "crictl", "ps", "-o", "json"],
                            text=True,
                            timeout=12,
                        )
                    )
                ),
            )

        def denied() -> None:
            """Require the unchanged manifest to still be refused by the gate."""
            result = subprocess.run(
                [*K, "create", "--dry-run=server", "-f", "-"],
                input=json.dumps(manifest),
                text=True,
                capture_output=True,
                timeout=12,
                check=False,
            )
            if (
                not result.returncode
                or "nl-writer-mount-requires-reviewed-gate" not in result.stderr
            ):
                msg = "Stale Pod denial not confirmed"
                raise RuntimeError(msg)

        def check_idle() -> None:
            """Run the remote writer controller's own idle verification."""
            subprocess.run(
                [
                    *REMOTE,
                    "python3",
                    "-I",
                    "-c",
                    "import runpy;runpy.run_path('/run/writer-controller.py')"
                    "['Watchdog']({'databases':['/srv/x-ui-lab/db/restart-proof/x-ui.db']})"
                    ".verify_database_idle()",
                ],
                check=True,
                timeout=12,
            )

        lock = "/var/tmp/real-writer.snNve0nj/lock"

        def lock_identity() -> str:
            """Return the pinned stat identity of the remote writer lock."""
            return subprocess.check_output(
                [*REMOTE, "stat", "-c", "%d:%i:%F:%u:%a:%h", lock], text=True
            ).strip()

        pinned = lock_identity()

        def check_lock() -> None:
            """Fail the rehearsal when the writer interlock changed identity."""
            if lock_identity() != pinned:
                msg = "Writer interlock changed"
                raise RuntimeError(msg)

        verify(uid, sample, denied, check_idle, check_lock)
        print(
            "Pod deletion acknowledged; no running CRI container for retired UID; "
            "stale recreation still denied."
        )
    finally:
        call("delete", "ns", NS, "--wait=true")
        if policy_created:
            call("delete", "-f", "-", body=POLICY.read_text())
        subprocess.run([*REMOTE, "rm", "-rf", "--", "/srv/x-ui-lab/db/restart-proof"], check=True)
