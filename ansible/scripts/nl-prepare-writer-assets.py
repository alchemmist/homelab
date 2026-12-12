"""Install inactive NL interlocks without touching any service, permit or database."""

import hashlib
import os
import socket
import stat
from pathlib import Path

SOURCE = Path("/var/lib/homelab-ha-staging/88329abf7f5862615baa4624c755bb8221fa1848/nl/writer-gate")
GATE = Path("/usr/local/libexec/vpn-writer-gate")
LOCK = Path("/var/lib/homelab-vpn-owner/writer.lock")
DIGEST = "be3dc3382bc4cb76635138fef62d6d66dcdf53ec8dbbf9437e501c08f47a4fe9"


def secure_parents(path: Path) -> None:
    """All path components must be real root-owned non-writable directories."""
    for directory in path.parents:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            failure = "Untrusted parent directory"
            raise RuntimeError(failure)


def install_new(path: Path, data: bytes, mode: int) -> None:
    """Create exclusively. Never truncate, replace, unlock or repair existing assets."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fchmod(out.fileno(), mode)
        os.fsync(out.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main() -> None:
    """Prepare both fixed paths only on the commissioned NL host."""
    if socket.gethostname().split(".")[0] != "socrat-2" or os.geteuid() != 0:
        failure = "Requires root on socrat-2"
        raise RuntimeError(failure)
    for path in (SOURCE, GATE, LOCK):
        secure_parents(path)
    info = SOURCE.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        failure = "Untrusted staged executable"
        raise RuntimeError(failure)
    data = SOURCE.read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGEST or any(os.path.lexists(p) for p in (LOCK, GATE)):
        failure = "Unexpected source or existing asset; inspect, do not replay"
        raise RuntimeError(failure)
    install_new(GATE, data, 0o755)
    install_new(LOCK, b"", 0o444)
    info = LOCK.lstat()
    print(
        f"Inactive writer assets prepared: dev={info.st_dev} "
        f"inode={info.st_ino}; no services changed"
    )


if __name__ == "__main__":
    main()
