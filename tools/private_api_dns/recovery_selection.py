"""Pin a rejected generation and restore only its verified rollback preimage."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

if __package__:
    from .stage_leaf import check
else:
    from stage_leaf import check


def private(path, directory=False):
    info = path.lstat()
    if (
        not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("PRIVATE_OWNER_REQUIRED")


def recover(root, region, pair=None):
    private(root, True)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pin = root / "recovery-selection.json"
        active = root / "readyz-client.pem"
        private(active)
        current = hashlib.sha256(active.read_bytes()).hexdigest()
        if pair is not None:
            rejected, selected = pair
            if (
                not all(re.fullmatch("[a-f0-9]{64}", v) for v in pair)
                or rejected == selected
            ):
                raise ValueError("INVALID_RECOVERY_PAIR")
            record = {"region": region, "rejected": rejected, "selected": selected}
            if not os.path.lexists(pin):
                if current != rejected:
                    raise ValueError("ACTIVE_GENERATION_CHANGED")
                with tempfile.NamedTemporaryFile(dir=root) as f:
                    f.write(json.dumps(record).encode())
                    f.flush()
                    os.fsync(f.fileno())
                    os.link(f.name, pin)
                    os.fsync(fd)
        private(pin)
        saved = json.loads(pin.read_bytes())
        selected = saved["selected"]
        rejected = saved["rejected"]
        if (
            saved["region"] != region
            or not all(re.fullmatch("[a-f0-9]{64}", v) for v in (selected, rejected))
            or selected == rejected
            or (pair is not None and record != saved)
        ):
            raise ValueError("RECOVERY_PIN_CONFLICT")
        if current not in (rejected, selected):
            raise ValueError("ACTIVE_GENERATION_CHANGED")
        mode = saved.get("mode", "recovery")
        if mode not in ("accepted", "recovery"):
            raise ValueError("UNKNOWN_SELECTION_MODE")
        prior = root / (
            f"accepted-{selected}.pem"
            if mode == "accepted"
            else f"previous-{selected}.pem"
        )
        private(prior)
        if hashlib.sha256(prior.read_bytes()).hexdigest() != selected:
            raise ValueError("ROLLBACK_PREIMAGE_CHANGED")
        check(prior, root / "cluster-ca.pem", root / "client-ca.pem", region)
        if current != selected:
            with tempfile.TemporaryDirectory(dir=root) as work:
                tmp = Path(work) / "restore"
                os.link(prior, tmp)
                os.replace(tmp, active)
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
