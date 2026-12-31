"""Poll only the owner journal. Never expose a credential to the checkout."""

import fcntl
import html
import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import TypedDict, cast
from urllib.request import urlopen


class Report(TypedDict):
    """The fields used by the local completion ledger."""

    score: float
    findings: list[object]


RETENTION_SECONDS = 30 * 24 * 3600
RETRY_LIMIT = 3
BACKOFF_SECONDS = 2 * 3600
ROOT = Path.home() / "mutation-851"
WORK = ROOT / "sandbox"
BASE = "https://rustfs.socrat.alchemmist.xyz/public/monori/mutation/"


def upload(key: str, data: bytes | None = None) -> None:
    """Retry transient DNS and verification failures with identical object bytes."""
    for delay in (5, 15, 30, 60, 0):
        try:
            transfer(key, data)
        except (OSError, ValueError, RuntimeError):
            if not delay:
                raise
            time.sleep(delay)
        else:
            return


def transfer(key: str, data: bytes | None) -> None:
    """Keep the writer key in Kubernetes, outside both runner and host workspace."""
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(90)
        client.connect(str(ROOT / "spool/upload.sock"))
        client.sendall((key + "\n").encode() + (data or b""))
        client.shutdown(socket.SHUT_WR)
        if client.recv(2) != b"ok":
            msg = "RustFS upload failed"
            raise RuntimeError(msg)
    if data is not None:
        with urlopen(BASE + key, timeout=40) as response:
            if response.read(len(data) + 1) != data:
                msg = "Public verification failed"
                raise ValueError(msg)


def execute(sha: str, scope: str, key: str) -> Report:
    """Separate PID, mount and home namespaces; no operator git, SSH or cloud configuration."""
    home = Path.home()
    cmd = [
        "bwrap",
        "--unshare-all",
        "--share-net",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        str(Path("/") / "tmp"),
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib",
        "/lib64",
    ]
    for src, dst in [
        ("/usr", "/usr"),
        *(
            (Path("/etc", name).resolve(), "/etc/" + name)
            for name in (
                "resolv.conf",
                "ca-certificates/extracted",
                "ssl/certs",
                "ssl/cert.pem",
                "hosts",
                "passwd",
                "group",
                "localtime",
                "ld.so.cache",
            )
        ),
        (ROOT / "bin/wasm-bindgen", "/tools/wasm-bindgen"),
        (home / ".local/bin/uv", "/tools/uv"),
        (home / ".cargo/bin", "/rust/bin"),
        (home / ".rustup", "/rustup"),
        (ROOT / "stage.sh", "/stage.sh"),
    ]:
        cmd += ["--ro-bind", str(src), dst]
    if scope == "back":
        group = Path("/proc/self/cgroup").read_text().strip()
        group = group.removeprefix("0::/")
        stats = Path("/sys/fs/cgroup") / group / "memory.stat"
        failures = ROOT / (key + ".back.failures")
        count = int(failures.read_text()) if failures.exists() else 0
        jobs = max(1, 4 >> min(count, 2))
        print(f"Backend admission ceiling: {jobs}", flush=True)
        cmd += [
            "--ro-bind",
            str(stats),
            "/memory.stat",
            "--ro-bind",
            str(ROOT / "admission.py"),
            "/admission.py",
            "--setenv",
            "BACKEND_JOBS",
            str(jobs),
        ]
    cmd += [
        "--bind",
        str(WORK),
        "/work",
        "--chdir",
        "/work",
        "/bin/bash",
        "/stage.sh",
        sha,
        scope,
    ]
    with (
        (ROOT / "stage.log").open("wb") as log,
        subprocess.Popen(cmd, stdout=log, stderr=log) as process,
    ):
        while process.poll() is None:
            try:
                process.wait(timeout=300)
            except subprocess.TimeoutExpired:
                if shutil.disk_usage(ROOT).free < 15 * 1024**3:
                    process.kill()
                    msg = "Low disk space"
                    raise RuntimeError(msg) from None
                try:
                    transfer(
                        key + "/heartbeat.json",
                        json.dumps(
                            {"stage": scope, "time": int(time.time()), "bytes": log.tell()}
                        ).encode(),
                    )
                except (OSError, ValueError, RuntimeError):
                    print("Heartbeat delayed; local computation continues", flush=True)
        if process.returncode:
            msg = f"{scope} failed; inspect private stage log"
            raise RuntimeError(msg)
    fd = os.open(WORK / "repo" / f"{scope}.json", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        result = json.loads(stream.read(16777216))
    if result["sha"] != sha or result["scope"] != scope:
        msg = "Wrong report"
        raise ValueError(msg)
    return cast("Report", result)


def publish(key: str, result: Report) -> dict[str, float]:
    """Render inert HTML; JSON is also the completion marker for this stage."""
    findings = result["findings"]
    page = (
        "<!doctype html><meta charset=utf-8><title>Monori mutation</title>"
        "<h1>Monori mutation</h1><pre>"
        + html.escape(json.dumps(result, indent=2, ensure_ascii=False))
        + "</pre>"
    )
    upload(key + ".html", page.encode())
    upload(key + ".json", json.dumps(result).encode())
    return {"score": result["score"], "count": len(findings)}


def tick() -> None:
    """Checkpoint only verified uploads and prune only keys from our local ledger."""
    with urlopen("https://api.github.com/repos/alchemmist/monori/issues/851", timeout=30) as resp:
        issue = json.load(resp)
    if issue["state"] != "open" or issue["user"]["login"] != "alchemmist":
        return
    match = re.search(r"<!-- mutation851 (\{.*\}) -->", issue["body"])
    if not match:
        return
    state = json.loads(match[1])
    expire()
    if state["phase"] != "sweep":
        return
    run(state)


def expire() -> None:
    """Retain smoke and production objects for the same thirty days."""
    for marker in ROOT.glob("*.done"):
        if time.time() - marker.stat().st_mtime > RETENTION_SECONDS and re.fullmatch(
            r"(?:test851|\d{8}-[a-f0-9]{40})", marker.stem
        ):
            for name in [
                "front.html",
                "front.json",
                "back.html",
                "back.json",
                "heartbeat.json",
                "summary.json",
            ]:
                upload(marker.stem + "/" + name)
            marker.unlink()
            (ROOT / (marker.stem + ".state")).unlink(missing_ok=True)


def run(state: dict[str, object]) -> None:
    """Resume the last incomplete stage, backing off on persistent tool failures."""
    key = f"{state['run']}-{state['sha']}"
    if not re.fullmatch(r"\d{8}-[a-f0-9]{40}", key):
        msg = "Invalid journal"
        raise ValueError(msg)
    done = ROOT / (key + ".done")
    if done.exists():
        return
    WORK.mkdir(exist_ok=True)
    path = ROOT / (key + ".state")
    stages = json.loads(path.read_text()) if path.exists() else {}
    for scope in ["front", "back"]:
        if scope in stages:
            continue
        failures = ROOT / (key + "." + scope + ".failures")
        if (
            failures.exists()
            and int(failures.read_text()) >= RETRY_LIMIT
            and time.time() - failures.stat().st_mtime < BACKOFF_SECONDS
        ):
            return
        upload(
            key + "/heartbeat.json",
            json.dumps({"stage": scope, "time": int(time.time()), "bytes": 0}).encode(),
        )
        cache = ROOT / (key + "." + scope + ".json")
        if cache.exists():
            result = json.loads(cache.read_text())
        else:
            count = int(failures.read_text()) if failures.exists() else 0
            try:
                result = execute(cast("str", state["sha"]), scope, key)
            except (OSError, ValueError, RuntimeError):
                failures.write_text(str(count + 1))
                raise
            failures.unlink(missing_ok=True)
            temp = cache.with_suffix(".pending")
            temp.write_text(json.dumps(result))
            temp.replace(cache)
        stages[scope] = publish(key + "/" + scope, result)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(stages))
        temp.replace(path)
        cache.unlink(missing_ok=True)
    upload(key + "/summary.json", json.dumps(stages).encode())
    done.touch()


if __name__ == "__main__":
    os.umask(0o077)
    with (ROOT / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tick()
