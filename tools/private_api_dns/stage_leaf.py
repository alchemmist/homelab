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


def run(args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=8)


def check(bundle, ca, client_ca, region):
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
        raise ValueError("WRONG_SUBJECT")
    run(["openssl", "verify", "-purpose", "sslclient", "-CAfile", client_ca, bundle])
    run(["openssl", "x509", "-in", bundle, "-noout", "-checkend", "60"])
    if run(["openssl", "x509", "-in", bundle, "-noout", "-pubkey"]) != run(
        ["openssl", "pkey", "-in", bundle, "-passin", "pass:", "-pubout"]
    ):
        raise ValueError("KEY_MISMATCH")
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
            raise ValueError("READINESS_FAILED")


def stage(root, region, expected, approved_sha256):
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("PRIVATE_DIRECTORY_REQUIRED")
    rootfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(rootfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(root / "recovery-selection.json"):
            raise ValueError("RECOVERY_SELECTION_PINNED")
        active = root / "readyz-client.pem"
        old = None
        if os.path.lexists(active):
            info = active.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077
                or info.st_uid != os.getuid()
            ):
                raise ValueError("UNSAFE_ACTIVE_PEM")
            old = hashlib.sha256(active.read_bytes()).hexdigest()
        if expected != (old or "absent"):
            raise ValueError("ACTIVE_GENERATION_CHANGED")
        key = root / "candidate.key"
        info = key.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o077
            or info.st_uid != os.getuid()
        ):
            raise ValueError("UNSAFE_CANDIDATE_KEY")
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            candidate = Path(tmp.name)
        try:
            with candidate.open("wb") as out:
                cert = (root / "candidate.crt").read_bytes()
                if hashlib.sha256(cert).hexdigest() != approved_sha256:
                    raise ValueError("APPROVED_LEAF_CHANGED")
                out.write(cert.rstrip() + b"\n" + key.read_bytes())
                out.flush()
                os.fsync(out.fileno())
            check(candidate, root / "cluster-ca.pem", root / "client-ca.pem", region)
            if old:
                backup = root / ("previous-" + old + ".pem")
                if not backup.exists():
                    os.link(active, backup)
                if not os.path.samefile(active, backup):
                    raise ValueError("BACKUP_CONFLICT")
                os.fsync(rootfd)
            os.replace(candidate, active)
            os.fsync(rootfd)
            return hashlib.sha256(active.read_bytes()).hexdigest()
        finally:
            candidate.unlink(missing_ok=True)
    finally:
        os.close(rootfd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("region", choices=("home", "moscow", "nl"))
    parser.add_argument(
        "expected", help="Previous bundle SHA256, or absent on first install"
    )
    parser.add_argument(
        "approved_sha256", help="SHA256 of PEM from the reviewed CSR readback"
    )
    args = parser.parse_args()
    print(stage(args.root, args.region, args.expected, args.approved_sha256))
