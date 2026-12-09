"""Report Prometheus data disk allocation per Thanos block directory.

A compactor may rename a file while walking; the last complete
sample is kept in that case.
"""

import os
import time
from contextlib import suppress
from pathlib import Path

PROMETHEUS_MARKER = "prometheus-kube-prometheus-stack-prometheus-db"
ALLOCATION_BLOCK_BYTES = 512
WARM_CANDIDATE_SUFFIX = "_cattle-monitoring-system_thanos-warm-s1-candidate"
WARM_WORKSHOP_DIRECTORY = "workshop-s3"
STORAGE_SUBDIRECTORY = "rancher/k3s/storage"
FIVE_MINUTE_ROLE = "socrat-thanos-5m"
ROLES = (
    ("raw", "socrat-thanos"),
    ("work", "socrat-thanos-work"),
    ("shelf", FIVE_MINUTE_ROLE),
    ("shelf", "socrat-thanos-1h"),
)


def allocated(path: str) -> int:
    """Read allocated bytes without following symlinks, falling back to logical size if needed."""
    stat = os.lstat(path)
    blocks: int | None = getattr(stat, "st_blocks", None)
    return stat.st_size if blocks is None else blocks * ALLOCATION_BLOCK_BYTES


def directory_bytes(path: str) -> int:
    """Sum allocation for the root and its entries without descending into linked directories."""
    total = allocated(path)
    for root, dirs, files in os.walk(path, followlinks=False):
        directory = Path(root)
        for name in dirs:
            total += allocated(os.fspath(directory / name))
        for name in files:
            total += allocated(os.fspath(directory / name))
    return total


def host_path(path: str, host_root: str) -> str:
    """Translate a path under the mounted host root to its /var/lib metric label."""
    prefix = host_root.rstrip("/")
    if path == prefix or path.startswith(prefix + "/"):
        return "/var/lib" + path[len(prefix) :]
    return path


def storage_rows(host_root: str) -> list[tuple[str, str, int]]:
    """Measure the mounted k3s volumes that hold Prometheus data and the warm workshop."""
    found: list[tuple[str, str, int]] = []
    storage = Path(host_root) / STORAGE_SUBDIRECTORY
    if not storage.is_dir():
        return found
    for entry in sorted(storage.iterdir(), key=lambda item: item.name):
        name = entry.name
        if os.environ.get("WARM_WORKSHOP") == "1" and name.endswith(WARM_CANDIDATE_SUFFIX):
            warm = entry / WARM_WORKSHOP_DIRECTORY
            if warm.is_dir():
                found.append(("warm", host_path(str(warm), host_root), directory_bytes(str(warm))))
            continue
        if PROMETHEUS_MARKER not in name or not entry.is_dir():
            continue
        found.append(("prometheus", "/var/lib/prometheus", directory_bytes(str(entry))))
    return found


def rows(host_root: str) -> list[tuple[str, str, int]]:
    """Measure configured trees, distinguishing retained raw data from the active workshop."""
    found = storage_rows(host_root)
    warm_workshop = os.environ.get("WARM_WORKSHOP") == "1"
    for role, dirname in ROLES:
        if dirname == FIVE_MINUTE_ROLE and os.environ.get("SKIP_OLD_FIVE") == "1":
            continue
        path = Path(host_root) / dirname
        if path.is_dir():
            target = os.fspath(path)
            found.append(
                (
                    "retained" if warm_workshop and role == "raw" else role,
                    host_path(target, host_root),
                    directory_bytes(target),
                )
            )
    return found


def render(node: str, entries: list[tuple[str, str, int]]) -> str:
    """Format one Prometheus gauge series per node, role and directory."""
    lines = [
        "# HELP socrat_metrics_directory_bytes Allocated bytes in one metrics cascade directory.",
        "# TYPE socrat_metrics_directory_bytes gauge",
    ]
    for role, path, size in entries:
        lines.append(
            f'socrat_metrics_directory_bytes{{node="{node}",role="{role}",path="{path}"}} {size}'
        )
    return "\n".join(lines) + "\n"


def write(path: str, body: str) -> None:
    """Replace the textfile only after writing the complete sample beside it."""
    destination = Path(path)
    temporary = destination.parent / (destination.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(body)
    temporary.replace(destination)


def main() -> None:
    """Keep the last complete sample if a compactor renames a file during the periodic walk."""
    node = os.environ["NODE_NAME"]
    host_root = os.environ.get("HOST_VAR_LIB", "/host/var/lib")
    output = os.environ.get("OUTPUT", "/textfile/socrat-metrics-disk.prom")
    interval = int(os.environ.get("INTERVAL_SECONDS", "30"))
    while True:
        with suppress(FileNotFoundError):
            write(output, render(node, rows(host_root)))
        time.sleep(interval)


if __name__ == "__main__":
    main()
