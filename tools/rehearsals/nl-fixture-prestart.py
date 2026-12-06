"""Disposable unit pre-start; never install this fixture grant on a VPN node."""

import json
import runpy
import socket
import subprocess
import sys

if socket.gethostname() != "lima-ingress-cni-evening":
    raise RuntimeError("fixture only")
root, uid, pin, image = sys.argv[1:]


def read(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=8).strip()


k = [
    "nsenter",
    "--net=/proc/1/ns/net",
    "--",
    "k3s",
    "kubectl",
    "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
    "--request-timeout=5s",
]


def sample():
    return json.loads(read(*k, "get", "--raw", "/api/v1/pods")), json.loads(
        read(
            "k3s",
            "crictl",
            "--config=/var/tmp/real-writer.snNve0nj/k3s/agent/etc/crictl.yaml",
            "ps",
            "-o",
            "json",
        )
    )


def denied():
    if (
        read("systemctl", "show", "nl-legacy-fixture", "-p", "LoadState", "--value")
        != "masked"
    ):
        raise RuntimeError("legacy service is not masked")
    result = subprocess.run(
        [
            *k,
            "-n",
            "nl-migration",
            "run",
            "prestart-probe",
            "--image=" + image,
            "--restart=Never",
            "--dry-run=server",
            "--command",
            "--",
            "/writer-gate",
            "cluster",
        ],
        text=True,
        capture_output=True,
        timeout=8,
    )
    if not result.returncode or "nl-migration-pod-freeze" not in result.stderr:
        raise RuntimeError("Pod creation not denied")


def same_lock():
    if read("stat", "-c", "%d:%i:%u:%a:%h", root + "/lock") != pin:
        raise RuntimeError("writer interlock changed")


w = runpy.run_path("/run/writer-controller.py")["Watchdog"](
    {"databases": [root + "/db/x-ui.db"]}
)
runpy.run_path("/run/writer-retirement.py")["verify_window"](
    uid, sample, denied, w.verify_database_idle, same_lock
)
