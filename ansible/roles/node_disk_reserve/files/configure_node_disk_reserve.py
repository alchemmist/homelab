"""Apply the node disk-reserve policy to node configuration files.

Deploy targets may only have the stdlib XML parser for local
files, so the import falls back to it.
"""

import argparse
import importlib
import json
import os
import shutil
import socket
import stat
import subprocess
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

try:
    from defusedxml.ElementTree import fromstring as xml_fromstring
except ImportError:
    stdlib_tree = importlib.import_module("xml.etree.ElementTree")
    xml_fromstring = stdlib_tree.fromstring

SYNCTHING_CONFIG = Path("/srv/syncthing/config/config.xml")
KUBELET_CONFIG = Path("/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/99-homelab-disk-reserve.conf")
RESULT = Path("/var/lib/homelab/node-disk-reserve-result.json")
PERCENT_MAX = 100


def atomic_write(path: Path, content: bytes, mode: int) -> None:
    """Write one file atomically with a fixed creation mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".homelab-tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def pause_folder(config_path: Path, folder_id: str) -> bool:
    """Pause one Syncthing folder via the API or a direct, guarded config edit."""
    tree = xml_fromstring(config_path.read_bytes())
    folder = next((f for f in tree.findall("folder") if f.get("id") == folder_id), None)
    if folder is None:
        msg = f"Missing Syncthing folder: {folder_id}"
        raise RuntimeError(msg)
    paused = folder.find("paused")
    if paused is not None and paused.text == "true":
        return False
    running = (
        subprocess.run(["pgrep", "-x", "syncthing"], capture_output=True, check=False).returncode
        == 0
    )
    if running:
        key = tree.findtext("gui/apikey")
        if not key:
            msg = "Syncthing API key is missing"
            raise RuntimeError(msg)
        endpoint = "http://127.0.0.1:8384/rest/config/folders/" + folder_id
        request = urllib.request.Request(
            endpoint,
            data=b'{"paused":true}',
            method="PATCH",
            headers={"X-API-Key": key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read()
        request = urllib.request.Request(endpoint, headers={"X-API-Key": key})
        with urllib.request.urlopen(request, timeout=10) as response:
            if not json.load(response)["paused"]:
                msg = "Syncthing did not confirm folder pause"
                raise RuntimeError(msg)
    else:
        if paused is None:
            paused = ET.SubElement(folder, "paused")
        paused.text = "true"
        atomic_write(
            config_path,
            ET.tostring(tree, encoding="utf-8", xml_declaration=True),
            stat.S_IMODE(config_path.stat().st_mode),
        )
    return True


def apply(policy: "dict[str, object]") -> "dict[str, object]":
    """Apply one node disk-reserve policy and report the resulting state."""
    if os.geteuid() != 0:
        msg = "Root authentication is required"
        raise RuntimeError(msg)
    if socket.gethostname().split(".")[0] != str(policy["node"]):
        msg = "Policy belongs to another node"
        raise RuntimeError(msg)
    service = str(policy.get("service", "k3s-agent.service"))
    config = cast("dict[str, object]", policy["kubelet"])
    if (
        config.get("kind") != "KubeletConfiguration"
        or config.get("apiVersion") != "kubelet.config.k8s.io/v1beta1"
    ):
        msg = "Invalid kubelet configuration type"
        raise RuntimeError(msg)
    low = cast("int", config["imageGCLowThresholdPercent"])
    high = cast("int", config["imageGCHighThresholdPercent"])
    if not 0 < low < high < PERCENT_MAX:
        msg = "Invalid image garbage collection thresholds"
        raise RuntimeError(msg)
    if not KUBELET_CONFIG.parent.is_dir():
        msg = "K3s kubelet configuration directory does not exist"
        raise RuntimeError(msg)
    backup = Path("/var/backups/homelab-node-disk-reserve") / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%S.%fZ"
    )
    backup.mkdir(parents=True, mode=0o700)
    shutil.copy2(SYNCTHING_CONFIG, backup / "syncthing-config.xml")
    previous = KUBELET_CONFIG.read_bytes() if KUBELET_CONFIG.exists() else None
    if previous is not None:
        shutil.copy2(KUBELET_CONFIG, backup / "kubelet.conf")
    paused_changed = pause_folder(SYNCTHING_CONFIG, str(policy["folder"]))
    content = (json.dumps(config, indent=2) + "\n").encode()
    changed = previous != content
    if changed:
        atomic_write(KUBELET_CONFIG, content, 0o600)
        try:
            subprocess.run(["systemctl", "restart", service], check=True, timeout=90)
            subprocess.run(["systemctl", "is-active", "--quiet", service], check=True)
        except (subprocess.SubprocessError, OSError):
            if previous is None:
                KUBELET_CONFIG.unlink(missing_ok=True)
            else:
                atomic_write(KUBELET_CONFIG, previous, 0o600)
            subprocess.run(["systemctl", "restart", service], timeout=90, check=False)
            raise
    disk = os.statvfs("/srv/syncthing")
    return {
        "node": policy["node"],
        "changed": changed or paused_changed,
        "folder": policy["folder"],
        "paused": True,
        "free_gib": round(disk.f_bavail * disk.f_frsize / 2**30, 2),
        "kubelet_config": str(KUBELET_CONFIG),
        "backup": str(backup),
    }


def main() -> None:
    """Execute the main operation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = apply(json.loads(args.policy.read_text()))
        result["status"] = "ok"
    except (
        RuntimeError,
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        ET.ParseError,
    ) as error:
        result = {"status": "error", "error": str(error)}
    if os.geteuid() == 0:
        atomic_write(RESULT, (json.dumps(result, indent=2) + "\n").encode(), 0o644)
    print(json.dumps(result))
    if result["status"] != "ok":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
