"""Switch a private on-host PEM only after direct authenticated API readback."""

import argparse
import fcntl
import hashlib
import os
import stat
import subprocess
import tempfile
from pathlib import Path

NAME = "api.socrat.alchemmist.xyz"
BACKENDS = ("10.250.0.1", "10.250.0.3", "10.250.0.41")


def run(args: "list[str | Path]") -> bytes:
    """Run one reviewed openssl/curl command with its output kept on stdout."""
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=8)


def check(bundle: Path, ca: Path, client_ca: Path, region: str) -> None:
    """Refuse any candidate that fails subject, chain, key or readiness."""
    if (
        run(
            [
                "openssl",
                "x509",
                "-in",
                bundle,
                "-noout",
                "-subject",
                "-nameopt",
                "RFC2253",
            ]
        )
        .decode()
        .strip()
        != f"subject=CN=socrat-api-readyz-{region}"
    ):
        msg = "WRONG_SUBJECT"
        raise ValueError(msg)
    run(["openssl", "verify", "-purpose", "sslclient", "-CAfile", client_ca, bundle])
    expiry: list[str | Path] = ["openssl", "x509", "-in", bundle, "-noout", "-checkend", "60"]
    run(expiry)
    if run(["openssl", "x509", "-in", bundle, "-noout", "-pubkey"]) != run(
        ["openssl", "pkey", "-in", bundle, "-passin", "pass:", "-pubout"]
    ):
        msg = "KEY_MISMATCH"
        raise ValueError(msg)
    for ip in BACKENDS:
        response = run(
            [
                "curl",
                "-q",
                "--noproxy",
                "*",
                "-fsS",
                "--max-time",
                "4",
                "--cacert",
                ca,
                "--cert",
                bundle,
                "--key",
                bundle,
                "--resolve",
                f"{NAME}:6443:{ip}",
                "--write-out",
                "\\n%{http_code}",
                f"https://{NAME}:6443/readyz",
            ]
        )
        if response != b"ok\n200":
            msg = "READINESS_FAILED"
            raise ValueError(msg)
    # The three sequential network reads can consume the remaining safety margin.
    run(expiry)


def active_digest(active: Path) -> str | None:
    """Check the private preimage under the directory lock, including after wire I/O."""
    if not os.path.lexists(active):
        return None
    info = active.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        msg = "UNSAFE_ACTIVE_PEM"
        raise ValueError(msg)
    return hashlib.sha256(active.read_bytes()).hexdigest()


def _publish(active: Path, candidate: Path, old: str | None, rootfd: int) -> str:
    """Publish the verified bundle while the caller still owns the directory lock."""
    if active_digest(active) != old:
        msg = "ACTIVE_GENERATION_CHANGED"
        raise ValueError(msg)
    if old:
        backup = active.parent / ("previous-" + old + ".pem")
        if not backup.exists():
            os.link(active, backup)
        if not active.samefile(backup):
            msg = "BACKUP_CONFLICT"
            raise ValueError(msg)
        os.fsync(rootfd)
        candidate.replace(active)
    else:
        # First installation must never replace a concurrent occupant.
        os.link(candidate, active)
        candidate.unlink()
    os.fsync(rootfd)
    return hashlib.sha256(active.read_bytes()).hexdigest()


def stage(root: Path, region: str, expected: str, approved_sha256: str) -> str:
    """Stage the approved leaf only through the full verified readback chain."""
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        msg = "PRIVATE_DIRECTORY_REQUIRED"
        raise ValueError(msg)
    rootfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(rootfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(root / "recovery-selection.json"):
            msg = "RECOVERY_SELECTION_PINNED"
            raise ValueError(msg)
        active = root / "readyz-client.pem"
        old = active_digest(active)
        if expected != (old or "absent"):
            msg = "ACTIVE_GENERATION_CHANGED"
            raise ValueError(msg)
        key = root / "candidate.key"
        info = key.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            msg = "UNSAFE_CANDIDATE_KEY"
            raise ValueError(msg)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            candidate = Path(tmp.name)
        try:
            with candidate.open("wb") as out:
                cert = (root / "candidate.crt").read_bytes()
                if hashlib.sha256(cert).hexdigest() != approved_sha256:
                    msg = "APPROVED_LEAF_CHANGED"
                    raise ValueError(msg)
                out.write(cert.rstrip() + b"\n" + key.read_bytes())
                out.flush()
                os.fsync(out.fileno())
            check(candidate, root / "cluster-ca.pem", root / "client-ca.pem", region)
            return _publish(active, candidate, old, rootfd)
        finally:
            candidate.unlink(missing_ok=True)
    finally:
        os.close(rootfd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("region", choices=("home", "moscow", "nl"))
    parser.add_argument("expected", help="Previous bundle SHA256, or absent on first install")
    parser.add_argument("approved_sha256", help="SHA256 of PEM from the reviewed CSR readback")
    args = parser.parse_args()
    print(stage(args.root, args.region, args.expected, args.approved_sha256))
