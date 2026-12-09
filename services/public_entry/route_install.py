"""Stage complete compiled route generations locally; never apply to a listener."""

import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path

from ci.quality.common import command
from services.public_entry.route_cli import OWNERS


class RouteInstaller:
    """Own a fresh directory, never adopt an existing/live directory.

    Single-writer contract. Validation runs before any filesystem mutation.
    A failure after replace can mean publication succeeded but durability is
    uncertain; callers must not infer rollback. No certificate/key files exist
    in this directory and no other directory is modified.
    """

    def __init__(self, directory: Path | str) -> None:
        """Create a fresh staging directory inside a trusted parent."""
        directory = Path(directory).absolute()
        directory.mkdir(mode=0o700, parents=False, exist_ok=False)
        self.directory = directory
        info = directory.stat()
        self._identity = info.st_dev, info.st_ino

    def stage(self, owners: tuple[str, ...]) -> None:
        """Compile an explicit nonempty owner set; never accept arbitrary route bytes.

        The checked-out compiler, not a caller-provided validation
        predicate, supplies the complete candidate; diagnostics are
        captured without logging them.
        """
        if (
            type(owners) is not tuple
            or not owners
            or any(type(o) is not str or o not in OWNERS for o in owners)
            or len(set(owners)) != len(owners)
        ):
            message = "explicit distinct reviewed owners required"
            raise ValueError(message)
        argv = [sys.executable, "-E", "-m", "services.public_entry.route_cli"]
        for owner in owners:
            argv.extend(("--owner", owner))
        try:
            proc = command(argv, timeout=90, allowed=range(-128, 256))
        except subprocess.TimeoutExpired:
            message = "route compilation timed out before publication"
            raise TimeoutError(message) from None
        if proc.returncode:
            message = f"route compilation rejected (exit {proc.returncode})"
            raise ValueError(message)
        if not proc.stdout.strip():
            message = "route compiler emitted no snapshot"
            raise ValueError(message)
        candidate = proc.stdout.encode()
        self._replace(candidate)

    def _replace(self, candidate: bytes) -> None:
        """Replace only the owned routes file, relative to the verified directory fd.

        Unknown fragments could retain routes or overwrite TLS
        ownership, so nothing besides routes.yaml may sit in the
        directory, and the temporary file's suffix is not a provider
        configuration extension.
        """
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        temporary = None
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != self._identity:
                message = "directory identity changed"
                raise ValueError(message)
            with os.scandir(fd) as entries:
                unexpected = any(entry.name != "routes.yaml" for entry in entries)
            if unexpected:
                message = "unexpected fragment in dedicated directory"
                raise ValueError(message)
            try:
                target = os.stat("routes.yaml", dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(target.st_mode) or target.st_nlink != 1:
                    message = "unsafe publication target"
                    raise ValueError(message)
            except FileNotFoundError:
                pass
            basename = ".candidate-" + secrets.token_hex(16)
            out = os.open(basename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            temporary = basename
            with os.fdopen(out, "wb") as stream:
                stream.write(candidate)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, "routes.yaml", src_dir_fd=fd, dst_dir_fd=fd)
            temporary = None
            os.fsync(fd)
        finally:
            try:
                if temporary is not None:
                    os.unlink(temporary, dir_fd=fd)
            finally:
                os.close(fd)
