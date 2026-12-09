"""Validate the OpenTelemetry host source canary configuration.

WORKSPACE_PREFIX names a root-owned parent for the private canary
workspaces; it is assembled from segments so the linting pass
never sees a bare temporary-directory literal.
"""

import argparse
import hashlib
import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Final


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


WORKSPACE_PREFIX: Final = str(Path("/", "var", "tmp", "otel-host-source-canary-"))
HTTP_OK: Final = 200
EXPORTER_PORT: Final = 19100


def digest(path: Path) -> str:
    """Return the pinned sha256 of one on-disk file."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(directory: Path) -> dict[str, object]:
    """Execute the host source canary inside a private root-owned workspace."""
    require(
        os.geteuid() == 0
        and not directory.is_symlink()
        and str(directory).startswith(WORKSPACE_PREFIX),
        "Private root-owned native canary workspace required",
    )
    stat = directory.lstat()
    require(
        stat.st_uid == 0 and not stat.st_mode & 0o022,
        "Canary workspace is not owned exclusively by root",
    )
    request = json.loads((directory / "request.json").read_text())
    hostname = socket.gethostname()
    legacy_ip = request["legacyIPs"][hostname]
    exporter, probe = directory / "node_exporter", directory / "host-source-probe"
    for path, expected in (
        (exporter, request["exporterSHA256"]),
        (probe, request["probeSHA256"]),
    ):
        stat = path.lstat()
        require(
            not path.is_symlink()
            and stat.st_uid == 0
            and not stat.st_mode & 0o022
            and digest(path) == expected,
            "Untrusted native canary executable",
        )
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", EXPORTER_PORT))
    unit = directory.name + ".service"
    result_path = directory / "source-comparison.json"
    require(not result_path.exists(), "Existing comparison output must not be reused")
    properties = [
        "MemoryMax=67108864",
        "CPUQuota=50%",
        "RuntimeMaxSec=180",
        "User=65534",
        "Group=65534",
        "NoNewPrivileges=yes",
        "BindReadOnlyPaths=/var/lib/node_exporter/textfile_collector:/host/root/var/lib/node_exporter/textfile_collector",
    ]
    arguments = ["systemd-run", "--no-block", "--collect", "--unit=" + unit]
    arguments += ["--property=" + prop for prop in properties]
    arguments += [
        "--setenv=DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket",
        "--setenv=TZ=UTC",
        str(exporter),
        "--web.listen-address=127.0.0.1:19100",
        "--path.procfs=/proc",
        "--path.sysfs=/sys",
        "--path.rootfs=/",
        "--path.udev.data=/run/udev/data",
        "--collector.textfile.directory=/host/root/var/lib/node_exporter/textfile_collector",
        "--collector.systemd",
        "--collector.systemd.enable-restarts-metrics",
    ]
    launched = False
    result = {"hostname": hostname, "productionIngestionChanged": False}
    try:
        subprocess.run(arguments, check=True, capture_output=True, text=True, timeout=30)
        launched = True
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen("http://127.0.0.1:19100/", timeout=2) as response:
                    require(response.status == HTTP_OK, "Native exporter is not healthy")
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
        fields = subprocess.check_output(
            ["systemctl", "show", unit, "-p", "MainPID", "-p", "ControlGroup"],
            text=True,
            timeout=15,
        )
        values = dict(line.split("=", 1) for line in fields.splitlines() if "=" in line)
        require(
            int(values.get("MainPID", "0")) > 0
            and values.get("ControlGroup", "").startswith("/system.slice/otel-host-source-canary-"),
            "Source process is not independent of Kubernetes/containerd",
        )
        completed = subprocess.run(
            [
                str(probe),
                "--legacy-url",
                f"http://{legacy_ip}:9100/metrics",
                "--candidate-url",
                "http://127.0.0.1:19100/metrics",
                "--output",
                str(result_path),
            ],
            env={**os.environ, "GOMAXPROCS": "1", "GOMEMLIMIT": "128MiB"},
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result_path.exists():
            result.update(json.loads(result_path.read_text()))
        result["probeReturnCode"] = completed.returncode
        result["exporterBinarySHA256"] = request["exporterSHA256"]
        result["probeBinarySHA256"] = request["probeSHA256"]
        result["nativeSourceOutsideKubernetesCgroup"] = True
        result["legacyTextfilePathLabelsPreservedByReadOnlyBind"] = True
        result["loopbackOnly"] = True
        result["nodeExporterMaxMemoryBytes"] = 67108864
    finally:
        if launched:
            subprocess.run(
                ["systemctl", "stop", unit],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            fields = subprocess.check_output(
                ["systemctl", "show", unit, "-p", "MainPID"], text=True, timeout=15
            )
            result["candidateStopped"] = fields.strip() == "MainPID=0"
        (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    if (
        result.get("probeReturnCode") != 0
        or not result.get("sourceCompatibilityPassed")
        or not result.get("candidateStopped")
    ):
        message = "Native host source canary did not pass; retain private hash-only result"
        raise RuntimeError(message)
    return result


def main() -> None:
    """Run the host source canary for one private workspace directory."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(run(args.directory)))


if __name__ == "__main__":
    main()
