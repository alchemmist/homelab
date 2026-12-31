"""Reclaim inactive test fixtures left by a running mutation stage."""

import base64
import fcntl
import hmac
import http.client
import json
import os
import re
import shutil
import stat
import time
from pathlib import Path

ROOT = Path.home() / "mutation-851"
FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW


def busy_dirs(root: Path) -> set[str]:
    """Protect open files and process working directories."""
    busy = set()
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            for link in [proc / "cwd", *(proc / "fd").iterdir()]:
                try:
                    target = link.readlink()
                except OSError:
                    continue
                if target.is_relative_to(root) and target != root:
                    busy.add(target.relative_to(root).parts[0])
        except OSError:
            continue
    return busy


def entries(fd: int) -> set[str]:
    """List a pinned directory, including non-regular entries."""
    with os.scandir(fd) as directory:
        return {entry.name for entry in directory}


def sweep(root: Path, parent: int) -> tuple[int, int]:
    """Only remove closed, unchanged, single-link test DB fixtures older than one hour."""
    cutoff = time.time() - 3600
    busy = busy_dirs(root)
    count = size = 0
    for name in entries(parent):
        if name in busy or not re.fullmatch(r"tmp[a-z0-9_]{8}", name):
            continue
        try:
            fd = os.open(name, FLAGS, dir_fd=parent)
        except (FileNotFoundError, NotADirectoryError):
            continue
        try:
            directory = os.fstat(fd)
            if directory.st_uid != os.getuid() or directory.st_mtime > cutoff:
                continue
            names = entries(fd)
            if (
                not {"test.db", ".auth_secret"}
                <= names
                <= {"test.db", ".auth_secret", ".encryption_key"}
            ):
                continue
            files = [os.stat(f, dir_fd=fd, follow_symlinks=False) for f in names]
            if any(
                not stat.S_ISREG(s.st_mode)
                or s.st_nlink != 1
                or s.st_uid != os.getuid()
                or s.st_mtime > cutoff
                for s in files
            ):
                continue
            if os.fstat(fd).st_mtime_ns != directory.st_mtime_ns:
                continue
            for f in names:
                os.unlink(f, dir_fd=fd)
            os.rmdir(name, dir_fd=parent)
            count += 1
            size += sum(s.st_blocks * 512 for s in files)
        finally:
            os.close(fd)
    return count, size


def fixtures(root: Path) -> tuple[int, int]:
    """Pin both legacy and per-stage directories without traversing links."""
    parent = os.open(root, FLAGS)
    try:
        count, size = sweep(root, parent)
        for name in entries(parent):
            if not re.fullmatch(r"stage\.[a-zA-Z0-9]{10}", name):
                continue
            try:
                child = os.open(name, FLAGS, dir_fd=parent)
            except (FileNotFoundError, NotADirectoryError):
                continue
            else:
                try:
                    n, b = sweep(root / name, child)
                    count += n
                    size += b
                finally:
                    os.close(child)
        return count, size
    finally:
        os.close(parent)


def authorization() -> str:
    """Use short-lived JWTs because the webhook stores inbound headers."""

    def encode(data: bytes) -> bytes:
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    now = int(time.time())
    claims = json.dumps({"iat": now, "exp": now + 30, "sub": "monori-gc"}).encode()
    payload = encode(b'{"alg":"HS256","typ":"JWT"}') + b"." + encode(claims)
    signature = hmac.digest((ROOT / "gc.jwt").read_bytes().strip(), payload, "sha256")
    return "Bearer " + (payload + b"." + encode(signature)).decode("ascii")


def request(*, active: bool) -> str:
    """Ask the workflow for a fixed action; never accept paths or commands."""
    previous = ROOT / "gc.json"
    payload = json.dumps(
        {
            "active": active,
            "previous": json.loads(previous.read_text()) if previous.exists() else None,
        }
    )
    conn = http.client.HTTPSConnection("n8n.socrat.alchemmist.xyz", timeout=15)
    try:
        conn.request(
            "POST",
            "/webhook/monori-851-cleanup",
            payload,
            {
                "Content-Type": "application/json",
                "Authorization": authorization(),
            },
        )
        response = conn.getresponse()
        if response.status != http.client.OK:
            raise ConnectionError(response.status)
        return str(json.loads(response.read(4096)).get("action"))
    finally:
        conn.close()


def collect() -> None:
    """Recheck exclusive ownership before removing disposable build trees."""
    root = ROOT / "sandbox"
    if not root.is_dir() or root.is_symlink():
        return
    with (ROOT / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            active = True
        else:
            active = False
            fcntl.flock(lock, fcntl.LOCK_UN)
        try:
            action = request(active=active)
        except (OSError, ValueError, http.client.HTTPException):
            print("Workflow unavailable; fixture-only safety pass", flush=True)
            action = "fixtures"
        count = size = 0
        if action == "sandbox" and not active:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if not shutil.rmtree.avoids_symlink_attacks:
                raise RuntimeError
            shutil.rmtree(root)
        elif action == "fixtures":
            count, size = fixtures(root)
        else:
            raise ValueError
        receipt = json.dumps(
            {
                "action": action,
                "fixtures": count,
                "fixtureBytes": size,
                "time": int(time.time()),
                "freeBytes": shutil.disk_usage(ROOT).free,
            }
        )
        print(receipt, flush=True)
        temp = ROOT / "gc.tmp"
        temp.write_text(receipt)
        temp.replace(ROOT / "gc.json")


if __name__ == "__main__":
    collect()
