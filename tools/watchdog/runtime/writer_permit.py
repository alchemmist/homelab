"""Move only the commissioned writer permit under the caller's node transaction lock."""

import ctypes
import os
import stat
from pathlib import Path


OWNER = Path("/var/lib/homelab-vpn-owner")
OPEN = "writer-cluster"
HELD = "writer-cluster.held"


def _move(source, target, expected, session, authorize, directory):
    """Never manufacture or overwrite a permit, or retry an uncertain rename."""
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:

        def evidence():
            info = os.fstat(fd)
            if (
                info.st_uid != 0
                or info.st_mode & 0o022
                or not os.path.samestat(info, directory.lstat())
            ):
                raise RuntimeError("Untrusted writer permit directory")
            st = os.stat(source, dir_fd=fd, follow_symlinks=False)
            if (
                st.st_uid != 0
                or st.st_mode != stat.S_IFREG | 0o444
                or st.st_nlink != 1
                or (st.st_dev, st.st_ino) != expected
            ):
                raise RuntimeError("Writer permit identity changed")
            if session.poll() is not None:
                raise RuntimeError("Coordinator disconnected")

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
            raise RuntimeError("Writer permit moved; inspect before continuing")
    finally:
        os.close(fd)


def withdraw(session, expected, verify_cluster_owner):
    """Close admission for future gated writers, without stopping a running Pod."""
    _move(OPEN, HELD, expected, session, verify_cluster_owner, OWNER)


def readmit(session, expected, verify_native_retired):
    """Reopen the same permit only after independently proving safe handback."""
    _move(HELD, OPEN, expected, session, verify_native_retired, OWNER)


def require_closed():
    """A visible writer grant, including a symlink, vetoes native pre-start."""
    if os.path.lexists(OWNER / OPEN):
        raise RuntimeError("Cluster writer admission is open")
