"""Additional NL pre-start veto. Success is not a native ownership grant."""

import argparse
import json
import socket
import stat
import subprocess
from pathlib import Path
from typing import cast

from server import CONFIG_PATH, Watchdog
from writer_permit import require_closed
from writer_retirement import local_inventory, verify_window

KUBECONFIG = "/etc/rancher/k3s/k3s.yaml"
CRI = "/var/lib/rancher/k3s/agent/etc/crictl.yaml"
LOCK = Path("/var/lib/homelab-vpn-owner/writer.lock")
IMAGE = (
    "ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b"
)


def require_denial() -> None:
    """Only a denial naming our policy and binding counts, never API unavailability."""
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "nl-writer-prestart-probe", "namespace": "x-ui"},
        "spec": {
            "nodeSelector": {"kubernetes.io/hostname": "socrat-2"},
            "containers": [
                {
                    "name": "primary",
                    "image": IMAGE,
                    "volumeMounts": [{"name": "db", "mountPath": "/etc/x-ui"}],
                }
            ],
            "volumes": [
                {
                    "name": "db",
                    "hostPath": {"path": "/srv/x-ui-lab/db", "type": "Directory"},
                }
            ],
        },
    }
    result = subprocess.run(
        [
            "/usr/local/bin/k3s",
            "kubectl",
            "--kubeconfig=" + KUBECONFIG,
            "--request-timeout=5s",
            "create",
            "--dry-run=server",
            "-f",
            "-",
        ],
        input=json.dumps(pod),
        text=True,
        capture_output=True,
        timeout=8,
        check=False,
    )
    if result.returncode != 1 or not all(
        fragment in result.stderr
        for fragment in (
            "ValidatingAdmissionPolicy 'nl-xui-writer'",
            "binding 'nl-xui-writer'",
            "nl-writer-mount-requires-reviewed-gate",
        )
    ):
        refusal = "Cannot confirm enforced stale writer denial"
        raise RuntimeError(refusal)


def verify(uid: str, device: int, inode: int) -> None:
    """Sample both inventories around the live configured database handle scan."""
    if socket.gethostname().split(".")[0] != "socrat-2":
        refusal = "Requires NL writer node"
        raise RuntimeError(refusal)

    def pinned() -> None:
        require_closed()
        info = LOCK.lstat()
        if (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink) != (
            device,
            inode,
            stat.S_IFREG | 0o444,
            0,
            1,
        ):
            refusal = "Changed NL writer lock"
            raise RuntimeError(refusal)

    config = cast("dict[str, object]", json.loads(Path(CONFIG_PATH).read_text()))
    w = Watchdog(config)
    if config.get("databases") != ["/srv/x-ui-lab/db/x-ui.db"]:
        refusal = "Unexpected primary database scope"
        raise RuntimeError(refusal)
    verify_window(
        uid,
        lambda: local_inventory(KUBECONFIG, CRI),
        require_denial,
        w.verify_database_idle,
        pinned,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uid")
    parser.add_argument("device", type=int)
    parser.add_argument("inode", type=int)
    args = parser.parse_args()
    verify(args.uid, args.device, args.inode)
