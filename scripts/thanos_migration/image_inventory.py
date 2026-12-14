"""Report aggregate CRI image references on socrat-1 without changing the runtime."""

import json
import re
import socket
import subprocess
import sys
from typing import cast

PREFIX = ("/usr/bin/sudo", "-n", "/usr/local/bin/k3s", "crictl")
INVALID = "incomplete or changing runtime inventory"
Rows = list[dict[str, object]]


def _rows(*, images: bool) -> Rows:
    args = ("images",) if images else ("ps", "-a")
    raw = subprocess.check_output(
        [*PREFIX, *args, "-o", "json"],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )
    payload: object = json.loads(raw)
    if not isinstance(payload, dict):
        raise TypeError(INVALID)
    rows = payload["images" if images else "containers"]
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError(INVALID)
    return cast("Rows", rows)


def _digest(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(INVALID)
    digest = value.rsplit("@", 1)[-1]
    if not re.fullmatch("sha256:[a-f0-9]{64}", digest):
        raise ValueError(INVALID)
    return digest


def _inventory(rows: Rows) -> dict[str, tuple[int, bool, tuple[str, ...]]]:
    result = {}
    for row in rows:
        identifier = _digest(row["id"])
        size, pinned = row["size"], row.get("pinned", True)
        references = row.get("repoDigests") or []
        if (
            identifier in result
            or type(size) not in (str, int)
            or not str(size).isdecimal()
            or int(str(size)) <= 0
            or type(pinned) is not bool
            or not isinstance(references, list)
        ):
            raise ValueError(INVALID)
        result[identifier] = (
            int(str(size)),
            pinned,
            tuple(sorted(_digest(ref) for ref in references)),
        )
    return result


def _containers(rows: Rows) -> set[tuple[str, str]]:
    result = set()
    for row in rows:
        identifier = row["id"]
        if not isinstance(identifier, str) or not identifier:
            raise ValueError(INVALID)
        result.add((identifier, _digest(row.get("imageId") or row["imageRef"])))
    if len({key for key, _ in result}) != len(rows):
        raise ValueError(INVALID)
    return result


def audit() -> dict[str, int]:
    """Require stable image and container identities and exclude pinned or unknown images."""
    images = _inventory(_rows(images=True))
    containers = _containers(_rows(images=False))
    if containers != _containers(_rows(images=False)) or images != _inventory(_rows(images=True)):
        raise ValueError(INVALID)
    used = set()
    for _, reference in containers:
        matches = {
            key for key, (_, _, refs) in images.items() if reference == key or reference in refs
        }
        if not matches:
            raise ValueError(INVALID)
        used.update(matches)
    sizes = [size for key, (size, pinned, _) in images.items() if not pinned and key not in used]
    return {
        "images": len(images),
        "containers": len(containers),
        "referenced_images": len(used),
        "unreferenced_unpinned_images": len(sizes),
        "unreferenced_unpinned_nominal_bytes": sum(sizes),
    }


def main() -> int:
    """Never print image names, container details, subprocess output or errors."""
    if socket.gethostname() != "socrat-1" or len(sys.argv) != 1:
        return 1
    try:
        print(json.dumps(audit(), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print(INVALID, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
