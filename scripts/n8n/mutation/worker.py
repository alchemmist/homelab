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
from urllib.request import urlopen

ROOT = Path.home() / "mutation-851"
WORK = ROOT / "sandbox"
BASE = "https://rustfs.socrat.alchemmist.xyz/public/monori/mutation/"


def upload(key, data=None):
    """Retry transient DNS and verification failures with identical object bytes."""
    for delay in (5, 15, 30, 60, 0):
        try:
            transfer(key, data)
            return
        except (OSError, ValueError, RuntimeError):
            if not delay:
                raise
            time.sleep(delay)


def transfer(key, data):
    """The writer key stays in Kubernetes, outside both runner and host workspace."""
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(90)
        client.connect(str(ROOT / "spool/upload.sock"))
        client.sendall((key + "\n").encode() + (data or b""))
        client.shutdown(socket.SHUT_WR)
        if client.recv(2) != b"ok":
            raise RuntimeError("RustFS upload failed")
    if data is not None:
        with urlopen(BASE + key, timeout=40) as response:
            if response.read(len(data) + 1) != data:
                raise ValueError("Public verification failed")


def execute(sha, scope, key):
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
        "/tmp",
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
                    raise RuntimeError("Low disk space")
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
            raise RuntimeError(f"{scope} failed; inspect private stage log")
    fd = os.open(WORK / "repo" / f"{scope}.json", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        result = json.loads(stream.read(16777216))
    if result["sha"] != sha or result["scope"] != scope:
        raise ValueError("Wrong report")
    return result


def publish(key, result):
    """Render inert HTML; JSON is also the completion marker for this stage."""
    findings = result["findings"]
    page = (
        "<!doctype html><meta charset=utf-8><title>Monori mutation</title><h1>Monori mutation</h1><pre>"
        + html.escape(json.dumps(result, indent=2, ensure_ascii=False))
        + "</pre>"
    )
    upload(key + ".html", page.encode())
    upload(key + ".json", json.dumps(result).encode())
    return {"score": result["score"], "count": len(findings)}


def tick():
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


def expire():
    """Retain smoke and production objects for the same thirty days."""
    for marker in ROOT.glob("*.done"):
        if time.time() - marker.stat().st_mtime > 2592000 and re.fullmatch(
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


def run(state):
    """Resume the last incomplete stage, backing off on persistent tool failures."""
    key = f"{state['run']}-{state['sha']}"
    if not re.fullmatch(r"\d{8}-[a-f0-9]{40}", key):
        raise ValueError("Invalid journal")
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
            and int(failures.read_text()) >= 3
            and time.time() - failures.stat().st_mtime < 7200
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
                result = execute(state["sha"], scope, key)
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
