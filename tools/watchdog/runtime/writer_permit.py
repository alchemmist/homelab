"""Move only the commissioned writer permit under the caller's node transaction lock."""

import ctypes
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

OWNER = Path("/var/lib/homelab-vpn-owner")
OPEN = "writer-cluster"
HELD = "writer-cluster.held"


def _move(
    source: str,
    target: str,
    expected: "tuple[int, int]",
    session: "subprocess.Popen[bytes]",
    authorize: "Callable[[], object]",
    directory: Path,
) -> None:
    """Never manufacture or overwrite a permit, or retry an uncertain rename."""
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:

        def evidence() -> None:
            info = os.fstat(fd)
            if (
                info.st_uid != 0
                or info.st_mode & 0o022
                or not os.path.samestat(info, directory.lstat())
            ):
                refusal = "Untrusted writer permit directory"
                raise RuntimeError(refusal)
            st = os.stat(source, dir_fd=fd, follow_symlinks=False)
            if (
                st.st_uid != 0
                or st.st_mode != stat.S_IFREG | 0o444
                or st.st_nlink != 1
                or (st.st_dev, st.st_ino) != expected
            ):
                refusal = "Writer permit identity changed"
                raise RuntimeError(refusal)
            if session.poll() is not None:
                refusal = "Coordinator disconnected"
                raise RuntimeError(refusal)

        evidence()
        authorize()
        evidence()
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        if rename(fd, source.encode(), fd, target.encode(), 1) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        os.fsync(fd)
        st = os.stat(target, dir_fd=fd, follow_symlinks=False)
        if (st.st_dev, st.st_ino) != expected or session.poll() is not None:
            refusal = "Writer permit moved; inspect before continuing"
            raise RuntimeError(refusal)
    finally:
        os.close(fd)


def withdraw(
    session: "subprocess.Popen[bytes]",
    expected: "tuple[int, int]",
    verify_cluster_owner: "Callable[[], object]",
) -> None:
    """Close admission for future gated writers, without stopping a running Pod."""
    _move(OPEN, HELD, expected, session, verify_cluster_owner, OWNER)


def readmit(
    session: "subprocess.Popen[bytes]",
    expected: "tuple[int, int]",
    verify_native_retired: "Callable[[], object]",
) -> None:
    """Reopen the same permit only after independently proving safe handback."""
    _move(HELD, OPEN, expected, session, verify_native_retired, OWNER)


def require_closed() -> None:
    """Veto native pre-start while any writer grant, including a symlink, is visible."""
    if os.path.lexists(OWNER / OPEN):
        refusal = "Cluster writer admission is open"
        raise RuntimeError(refusal)
