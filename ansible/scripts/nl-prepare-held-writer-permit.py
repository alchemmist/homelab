"""Commission only a CLOSED permit inode, never a writer or a service start."""

import os
import socket
import stat
from pathlib import Path

OWNER = Path("/var/lib/homelab-vpn-owner")


def prepare() -> None:
    """Exclusively create the held file, leaving public and writer admission untouched."""
    if socket.gethostname().split(".")[0] != "socrat-2" or os.geteuid() != 0:
        message = "Expected root on NL"
        raise RuntimeError(message)
    fd = os.open(OWNER, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        st = os.fstat(fd)
        if st.st_uid != 0 or st.st_mode & 0o022 or not os.path.samestat(st, OWNER.lstat()):
            message = "Unsafe permit directory"
            raise RuntimeError(message)
        pin = os.stat("writer.lock", dir_fd=fd, follow_symlinks=False)
        if (pin.st_dev, pin.st_ino, pin.st_uid, pin.st_nlink, pin.st_mode) != (
            2049,
            140353,
            0,
            1,
            stat.S_IFREG | 0o444,
        ):
            message = "Unexpected lifetime interlock"
            raise RuntimeError(message)
        if os.path.lexists(OWNER / "writer-cluster"):
            message = "Writer grant exists"
            raise RuntimeError(message)
        held = os.open(
            "writer-cluster.held",
            os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY,
            0o444,
            dir_fd=fd,
        )
        try:
            os.fchmod(held, 0o444)
            os.fsync(held)
            s = os.fstat(held)
        finally:
            os.close(held)
        os.fsync(fd)
        if os.path.lexists(OWNER / "writer-cluster") or not os.path.samestat(
            s, (OWNER / "writer-cluster.held").lstat()
        ):
            message = "Changed during commissioning; inspect"
            raise RuntimeError(message)
        print(f"Closed writer permit: {s.st_dev}:{s.st_ino}")
    finally:
        os.close(fd)


if __name__ == "__main__":
    prepare()
