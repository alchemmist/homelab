#!/usr/bin/env python3
"""Install pinned upstream MCP clients and reuse existing Viewer credentials, without rotation.

ARTIFACTS carries the upstream v0.18.0 checksums.txt: no
latest/main and no prerelease auto-upgrade.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.18.0"
ARTIFACTS = {
    ("Linux", "x86_64"): (
        "linux_amd64",
        "50030346594a4b8d89294f3a2cb9e253caa0bd75e69fefbd9add289cafd6c27c",
    ),
    ("Linux", "aarch64"): (
        "linux_arm64",
        "e4027f7a47178a3d69ac0974b5cbef5312a855d43b60a4a2686a3db83ed8461e",
    ),
    ("Linux", "arm64"): (
        "linux_arm64",
        "e4027f7a47178a3d69ac0974b5cbef5312a855d43b60a4a2686a3db83ed8461e",
    ),
    ("Darwin", "arm64"): (
        "darwin_all",
        "d69df80c4a1459251d74537a565ee725c717475ae956d5c596b1d41792a8cc2e",
    ),
    ("Darwin", "x86_64"): (
        "darwin_all",
        "d69df80c4a1459251d74537a565ee725c717475ae956d5c596b1d41792a8cc2e",
    ),
}


def private_write(path: Path, data: bytes) -> None:
    """Write data to a path atomically after rejecting unsafe directories."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent.is_symlink() or path.parent.stat().st_uid != os.getuid():
        msg = "Unsafe credentials directory"
        raise ValueError(msg)
    path.parent.chmod(0o700)
    if path.exists() and (path.is_symlink() or path.stat().st_uid != os.getuid()):
        msg = "Unsafe destination"
        raise ValueError(msg)
    fd, tmp = tempfile.mkstemp(prefix=".mcp-", dir=path.parent)
    staged = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        staged.replace(path)
    finally:
        if staged.exists():
            staged.unlink()


def install_runtime(target: Path, *, offline: bool, archive: Path | None) -> None:
    """Install pinned stdio clients and the checksum-verified MCP server binary.

    The archive extraction accepts a single regular file,
    never archive paths or symlinks.
    """
    for name in ("run-official-mcp.py", "mcp-credential.py"):
        private_write(target / "bin" / name, (ROOT / "scripts" / name).read_bytes())
    npm = target / "npm"
    npm.mkdir(parents=True, exist_ok=True)
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(ROOT / "deploy/mcp/clients" / name, npm / name)
    subprocess.run(
        [sys.executable, "-I", str(ROOT / "deploy/mcp/clients/patch_npm.py"), "argo"]
        + (["--offline"] if offline else []),
        cwd=npm,
        check=True,
        timeout=120,
    )
    subprocess.run(
        [
            "npm",
            "ci",
            "--strict-peer-deps",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
        ]
        + (["--offline"] if offline else []),
        cwd=npm,
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=120,
    )
    art = ARTIFACTS.get((platform.system(), platform.machine()))
    if not art:
        msg = "Platform not reviewed; add a verified stable release artifact/checksum first."
        raise SystemExit(msg)
    suffix, digest = art
    url = (
        f"https://github.com/prometheus/prometheus-mcp/releases/download/"
        f"v{VERSION}/prometheus-mcp-server_{VERSION}_{suffix}.tar.gz"
    )
    if offline and not archive:
        msg = "Offline setup requires a checksum-verified --archive"
        raise ValueError(msg)
    data = archive.read_bytes() if archive else urllib.request.urlopen(url, timeout=90).read()
    if hashlib.sha256(data).hexdigest() != digest:
        msg = "Upstream archive checksum mismatch"
        raise ValueError(msg)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive_file:
        try:
            member = archive_file.getmember("prometheus-mcp-server")
        except KeyError:
            msg = "Expected regular binary"
            raise ValueError(msg) from None
        extracted = archive_file.extractfile(member)
        if extracted is None or not member.isfile():
            msg = "Expected regular binary"
            raise ValueError(msg)
        binary = extracted.read()
    dest = target / f"prometheus-{VERSION}/prometheus-mcp-server"
    dest.parent.mkdir(parents=True, exist_ok=True)
    private_write(dest, binary)
    dest.chmod(0o755)


def write_viewer_credentials(ssh_host: str, folder: Path) -> None:
    """Reuse existing Grafana Viewer credentials without rotating them.

    Only a filename is stored in the HTTP config, never an
    inline credential.
    """
    cmd = (
        "K3S_CONFIG_FILE=/dev/null kubectl -n cattle-monitoring-system "
        "get secret grafana-mcp-credentials -o json"
    )
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", ssh_host, cmd],
        capture_output=True,
        check=True,
        timeout=30,
    )
    secret = json.loads(result.stdout)["data"]
    for key, name in [
        ("client-token", "grafana-client-token"),
        ("grafana-token", "grafana-viewer-token"),
    ]:
        private_write(folder / name, base64.b64decode(secret[key]))
    private_write(
        folder / "metrics-http.yaml",
        (
            "bearer_token_file: "
            + json.dumps(str(folder / "grafana-viewer-token"))
            + "\nfollow_redirects: false\n"
        ).encode(),
    )


def configure_project_files(project: Path, *, target: Path, folder: Path) -> None:
    """Install cached-path settings into an ignored project MCP config."""
    destination = project / ".agents/local/mcp.json"
    relative = ".agents/local/mcp.json"
    if (
        (project / ".agents").is_symlink()
        or destination.parent.is_symlink()
        or destination.is_symlink()
    ):
        msg = "Refuse symlink project config"
        raise ValueError(msg)
    tracked = (
        subprocess.run(
            ["git", "-C", str(project), "ls-files", "--error-unmatch", relative],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    ignored = (
        subprocess.run(
            ["git", "-C", str(project), "check-ignore", "-q", relative], check=False
        ).returncode
        == 0
    )
    if tracked or not ignored:
        msg = (
            "Refuse to overwrite tracked/unignored project config; "
            "use an ignored local configuration."
        )
        raise ValueError(msg)
    if destination.exists():
        private_write(
            folder / "project-backups" / ("mcp-" + str(time.time_ns()) + ".json"),
            destination.read_bytes(),
        )
    config = json.loads((ROOT / ".agents/mcp.example.json").read_text())
    for server in config["servers"].values():
        if server.get("command") == "python3":
            server["args"] = [
                str(target / "bin" / "run-official-mcp.py")
                if arg == "scripts/run-official-mcp.py"
                else arg
                for arg in server.get("args", [])
            ]
        for argv in server.get("headerCommands", {}).values():
            if argv[:2] != ["python3", "scripts/mcp-credential.py"]:
                msg = "Unrecognized credential helper"
                raise ValueError(msg)
            argv[1] = str(target / "bin" / "mcp-credential.py")
    private_write(destination, (json.dumps(config, indent=2) + "\n").encode())
    print(
        "Ignored project MCP settings updated with cached runtime paths; "
        "old private settings backed up. Tracked work untouched."
    )


def main() -> None:
    """Execute main."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ssh-host", default="socrat-0")
    p.add_argument(
        "--archive",
        type=Path,
        help="Previously downloaded release archive; the pinned checksum is still mandatory",
    )
    p.add_argument(
        "--offline",
        action="store_true",
        help="Use the existing npm cache; combine with --archive",
    )
    p.add_argument(
        "--configure-project",
        type=Path,
        help=(
            "Install cached-path settings into a checkout where .agents/local/mcp.json remains "
            "ignored/untracked; backup first, never merge/reset tracked work"
        ),
    )
    args = p.parse_args()
    target = Path.home() / ".local/share/homelab/mcp"
    install_runtime(target, offline=args.offline, archive=args.archive)
    folder = Path.home() / ".config/homelab/mcp"
    write_viewer_credentials(args.ssh_host, folder)
    if args.configure_project:
        configure_project_files(args.configure_project.resolve(), target=target, folder=folder)
    print(
        "Installed pinned official stdio clients; existing Grafana Viewer/client "
        "credentials reused, not rotated."
    )
    print(
        "n8n requires owner to enable Instance-level MCP; Umami requires its own "
        "authorized API key. See docs/platform/agent-access/official-mcp.md."
    )


if __name__ == "__main__":
    main()
