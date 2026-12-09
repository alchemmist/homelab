"""Manually exercise rendered Samba in disposable Docker resources."""

import ipaddress
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

from tests.medium.test_tavrik_chart import object_named, render

SERVICE_CONNECT_BUDGET_SECONDS = 3


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run Docker without exposing captured credentials or command diagnostics."""
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=90, check=False
    )
    if check and result.returncode:
        msg = "Disposable SMB check failed"
        raise RuntimeError(msg)
    return result


def main() -> None:
    """Verify access control, rename and persistence through the SMB interface."""
    objects = render("smb.enabled=true")
    config = object_named(objects, "ConfigMap", "tavrik-smb")["data"]
    pod = object_named(objects, "Deployment", "tavrik-smb")["spec"]["template"]["spec"]
    container = pod["containers"][0]
    image = container["image"]
    name = "tavrik-smb-test-" + secrets.token_hex(6)
    cleanup_failed = False
    with tempfile.TemporaryDirectory(prefix=name) as directory:
        root = Path(directory)
        for filename, contents in config.items():
            (root / filename).write_text(contents)
        password = secrets.token_hex(24)
        (root / "password").write_text(password)
        (root / "auth").write_text("username = tavrik\npassword = " + password + "\n")
        (root / "wrong").write_text("username = tavrik\npassword = incorrect\n")
        payload = b"synthetic-photo\x00\xff\x01" * 1024
        (root / "original").write_bytes(payload)
        for path in root.iterdir():
            path.chmod(0o644)
        try:
            docker("volume", "create", name)
            docker("network", "create", "--internal", name)
            docker(
                "run",
                "--rm",
                "-v",
                name + ":/share",
                "--entrypoint",
                "sh",
                image,
                "-c",
                "chown 10002:10002 /share; chmod 0770 /share",
            )

            def start() -> None:
                """Start a fresh server with the rendered security boundary."""
                args = [
                    "run",
                    "-d",
                    "--name",
                    name,
                    "--network",
                    name,
                    "--dns=192.0.2.1",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                ]
                args += [
                    "--user=10002:10002",
                    "--read-only",
                    "--tmpfs",
                    "/state:uid=10002,gid=10002,mode=0700",
                    "--tmpfs",
                    "/tmp:uid=10002,gid=10002,mode=0700",
                    "-v",
                    str(root / "passwd") + ":/etc/passwd:ro",
                    "-v",
                    str(root / "group") + ":/etc/group:ro",
                ]
                args += [
                    "-v",
                    name + ":/share",
                    "-v",
                    directory + ":/config:ro",
                    "-v",
                    str(root / "password") + ":/credentials/password:ro",
                    "--entrypoint",
                    "sh",
                    image,
                    "/config/start.sh",
                ]
                docker(*args)
                for _ in range(10):
                    running = docker(
                        "inspect", "--format", "{{.State.Running}}", name
                    ).stdout.strip()
                    if running != "true":
                        msg = "SMB server exited during startup"
                        raise RuntimeError(msg)
                    if client("ls", check=False).returncode == 0:
                        return
                    time.sleep(1)
                msg = "SMB server did not become ready"
                raise RuntimeError(msg)

            def client(
                command: str,
                *,
                auth: str = "auth",
                check: bool = True,
                protection: str = "encrypt",
                protocol: str = "SMB3",
            ) -> subprocess.CompletedProcess[str]:
                """Use encrypted SMB with credentials supplied by a private file."""
                address = docker(
                    "inspect",
                    "--format",
                    "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                    name,
                ).stdout.strip()
                try:
                    address = str(ipaddress.IPv4Address(address))
                except ipaddress.AddressValueError as exc:
                    msg = (
                        "Disposable SMB server has no valid IPv4 address; "
                        "cannot run the DNS-isolated client"
                    )
                    raise RuntimeError(msg) from exc
                args = [
                    "run",
                    "--rm",
                    "--network",
                    name,
                    "-v",
                    directory + ":/test",
                    "--entrypoint",
                    "smbclient",
                    image,
                    "//tavrik-smb.tavrik.svc.cluster.local/photos",
                    "-I",
                    address,
                    "--timeout=2",
                    "-p",
                    "1445",
                    "--client-protection=" + protection,
                    "--option=client smb encrypt=" + ("off" if protection == "off" else "required"),
                    "-m",
                    protocol,
                    "--option=client min protocol=NT1",
                ]
                args += ["-N"] if auth == "guest" else ["-A", "/test/" + auth]
                return docker(*args, "-c", command, check=check)

            start()
            started = time.monotonic()
            client("cd .")
            elapsed = time.monotonic() - started
            assert elapsed < SERVICE_CONNECT_BUDGET_SECONDS, (
                f"Service-name connection took {elapsed:.3f}s with DNS blocked"
            )
            encryption = docker(
                "exec",
                name,
                "testparm",
                "-s",
                "--parameter-name=server smb encrypt",
                "/config/smb.conf",
            ).stdout.strip()
            assert encryption == "required"
            assert client("ls", protocol="SMB2_10", protection="off", check=False).returncode != 0
            assert client("ls", protocol="NT1", protection="off", check=False).returncode != 0
            assert client("ls", auth="guest", check=False).returncode != 0
            assert client("ls", auth="wrong", check=False).returncode != 0
            transfer = (
                "put /test/original upload.tmp; "
                "rename upload.tmp photo.jpg; get photo.jpg /test/readback"
            )
            client(transfer)
            assert (root / "readback").read_bytes() == payload
            docker("rm", "-f", name)
            start()
            client("get photo.jpg /test/after-replacement")
            assert (root / "after-replacement").read_bytes() == payload
        finally:
            for args in [
                ("rm", "-f", name),
                ("network", "rm", name),
                ("volume", "rm", name),
            ]:
                if docker(*args, check=False).returncode:
                    cleanup_failed = True
        if cleanup_failed:
            cleanup_msg = "Disposable SMB cleanup failed"
            raise RuntimeError(cleanup_msg)
    print("SMB authentication, rename, byte integrity and replacement persistence passed")


if __name__ == "__main__":
    main()
