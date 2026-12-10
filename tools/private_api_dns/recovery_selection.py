"""Pin a rejected generation and restore only its verified rollback preimage."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import cast

if __package__:
    from .stage_leaf import check
else:  # isolated sibling invocation (python3 -I from the install directory)
    from stage_leaf import check

__all__ = ["check", "private", "recover"]

HEX64 = re.compile("[a-f0-9]{64}")


def private(path: Path, *, directory: bool = False) -> None:
    """Refuse any path not owned and privately permissioned by this user."""
    info = path.lstat()
    if (
        not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        msg = "PRIVATE_OWNER_REQUIRED"
        raise ValueError(msg)


def recover(
    root: Path,
    region: str,
    pair: tuple[str, str] | None = None,
) -> str:
    """Pin a rejected generation and restore only its verified rollback preimage."""
    private(root, directory=True)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pin = root / "recovery-selection.json"
        active = root / "readyz-client.pem"
        private(active)
        current = hashlib.sha256(active.read_bytes()).hexdigest()
        record: dict[str, str] | None = None
        if pair is not None:
            rejected, selected = pair
            if not all(HEX64.fullmatch(v) for v in pair) or rejected == selected:
                msg = "INVALID_RECOVERY_PAIR"
                raise ValueError(msg)
            record = {"region": region, "rejected": rejected, "selected": selected}

            if not os.path.lexists(pin):
                if current != rejected:
                    msg = "ACTIVE_GENERATION_CHANGED"
                    raise ValueError(msg)
                with tempfile.NamedTemporaryFile(dir=root) as f:
                    f.write(json.dumps(record).encode())
                    f.flush()
                    os.fsync(f.fileno())
                    os.link(f.name, pin)
                    os.fsync(fd)
        private(pin)
        saved = cast("dict[str, object]", json.loads(pin.read_bytes()))
        selected = cast("str", saved["selected"])
        rejected = cast("str", saved["rejected"])
        if (
            saved["region"] != region
            or not all(HEX64.fullmatch(v) for v in (selected, rejected))
            or selected == rejected
            or (record is not None and record != saved)
        ):
            msg = "RECOVERY_PIN_CONFLICT"
            raise ValueError(msg)
        if current not in (rejected, selected):
            msg = "ACTIVE_GENERATION_CHANGED"
            raise ValueError(msg)
        mode = saved.get("mode", "recovery")
        if mode not in ("accepted", "recovery"):
            msg = "UNKNOWN_SELECTION_MODE"
            raise ValueError(msg)
        prior = root / (
            f"accepted-{selected}.pem" if mode == "accepted" else f"previous-{selected}.pem"
        )
        private(prior)
        if hashlib.sha256(prior.read_bytes()).hexdigest() != selected:
            msg = "ROLLBACK_PREIMAGE_CHANGED"
            raise ValueError(msg)
        check(prior, root / "cluster-ca.pem", root / "client-ca.pem", region)
        if current != selected:
            with tempfile.TemporaryDirectory(dir=root) as work:
                tmp = Path(work) / "restore"
                os.link(prior, tmp)
                tmp.replace(active)
                os.fsync(fd)
        return selected
    finally:
        os.close(fd)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("region", choices=("home", "moscow", "nl"))
    p.add_argument("--pin", nargs=2, metavar=("REJECTED", "SELECTED"))
    a = p.parse_args()
    print(recover(a.root, a.region, a.pin))
