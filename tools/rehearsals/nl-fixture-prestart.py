#!/usr/bin/env python3
"""Disposable unit pre-start; never install this fixture grant on a VPN node."""

import json
import runpy
import socket
import subprocess
import sys

if socket.gethostname() != "lima-ingress-cni-evening":
    why = "fixture only"
    raise RuntimeError(why)
root, uid, pin, image = sys.argv[1:]


def read(*cmd: str) -> str:
    """Capture one fixed operator command's output with a hard timeout."""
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


def sample() -> "tuple[object, object]":
    """Sample the live pod table and container inventory of the real node."""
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


def denied() -> None:
    """Prove the legacy fixture stays masked and its pod stays uncreatable."""
    if read("systemctl", "show", "nl-legacy-fixture", "-p", "LoadState", "--value") != "masked":
        masked = "legacy service is not masked"
        raise RuntimeError(masked)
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
        check=False,
    )
    if not result.returncode or "nl-migration-pod-freeze" not in result.stderr:
        refused = "Pod creation not denied"
        raise RuntimeError(refused)


def same_lock() -> None:
    """Confirm the writer interlock inode still matches the pinned stat row."""
    if read("stat", "-c", "%d:%i:%u:%a:%h", root + "/lock") != pin:
        changed = "writer interlock changed"
        raise RuntimeError(changed)


w = runpy.run_path("/run/writer-controller.py")["Watchdog"]({"databases": [root + "/db/x-ui.db"]})
runpy.run_path("/run/writer-retirement.py")["verify_window"](
    uid, sample, denied, w.verify_database_idle, same_lock
)
