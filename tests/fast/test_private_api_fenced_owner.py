"""Fence takeover semantics: killed writers, forked processes, collected owners."""

import gc
import json
import multiprocessing as mp
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, cast
from weakref import ref

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement


def test_killed_writer_leaves_only_floor(tmp_path: Path) -> None:
    root = tmp_path / "owner"
    initialize(root)
    ready: dict[str, bool] = {}
    proof: dict[str, str] = {}
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    child = """import json,sys,time
from tools.private_api_dns.fenced_owner import FencedOwner
from tools.private_api_dns.shadow import SITES
x=FencedOwner(sys.argv[1],{w:bytes.fromhex(k) for w,k in json.loads(sys.argv[2]).items()},clock=time.monotonic)
for g,s in [(83,'home'),(84,'moscow')]:
 n=x.begin(g);print(n,flush=True)
 for w,h in json.loads(input()).items():x.record(n,w,{z:z==s for z in SITES},bytes.fromhex(h))
 assert x.commit(n,0,lambda _,t:(f'"{g}"',) if t=='TXT' else (SITES[s],))
 print(x.current().site,flush=True)
time.sleep(30)"""
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            child,
            str(root),
            json.dumps({w: k.hex() for w, k in pins.items()}),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
    ) as p:
        stdout = cast("IO[str]", p.stdout)
        stdin = cast("IO[str]", p.stdin)
        try:
            for g, s in [(83, "home"), (84, "moscow")]:
                n = stdout.readline().strip()
                ready = {z: z == s for z in SITES}
                proof = {
                    w: keys[w].sign(statement(w, g, n, ready)).hex() for w in ("home", "moscow")
                }
                stdin.write(json.dumps(proof) + "\n")
                stdin.flush()
                assert stdout.readline().strip() == s
            with pytest.raises(BlockingIOError):
                FencedOwner(root, pins, clock=time.monotonic)
        finally:
            p.kill()
            p.wait(timeout=4)
    x = FencedOwner(root, pins, clock=time.monotonic)
    try:
        assert x.current() is None
        for g in (83, 84):
            with pytest.raises(ValueError, match="STALE"):
                x.begin(g)
        new = x.begin(85)
        with pytest.raises(ValueError, match="UNAUTHENTICATED"):
            x.record(new, "home", ready, bytes.fromhex(proof["home"]))
        assert x.current() is None
        for w in ("home", "moscow"):
            x.record(new, w, ready, keys[w].sign(statement(w, 85, new, ready)))
        assert x.commit(new, 0, lambda _, t: ('"85"',) if t == "TXT" else (SITES["moscow"],))
    finally:
        x.close()
    with pytest.raises(ValueError, match="CLOSED"):
        x.current()
    (root / "floor").unlink()
    with pytest.raises(FileNotFoundError):
        FencedOwner(root, pins, clock=time.monotonic)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "empty",
        "legacy",
        "lower-digit",
        "checksum",
        "truncated",
        "trailing",
        "world-readable",
        "symlink",
    ],
)
def test_failed_restart_never_reinitializes(tmp_path: Path, fault: str) -> None:
    root = tmp_path / "owner"
    initialize(root)
    pins = {
        w: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for w in SITES
    }
    first = FencedOwner(root, pins, clock=time.monotonic)
    first.begin(84)
    first.close()
    p = root / "floor"
    good = p.read_bytes()
    if fault == "missing":
        p.unlink()
    elif fault == "symlink":
        target = tmp_path / "other"
        p.rename(target)
        p.symlink_to(target)
    elif fault == "world-readable":
        p.chmod(0o644)
    else:
        bad = {
            "empty": b"",
            "legacy": b"84\n",
            "lower-digit": good.replace(b":84:", b":64:"),
            "checksum": good[:-3] + (b"00" if good[-3:-1] != b"00" else b"11") + b"\n",
            "truncated": good[:-5],
            "trailing": good + b"x" * 256,
        }[fault]
        p.write_bytes(bad)
    before = p.read_bytes() if p.exists() else None
    with pytest.raises((ValueError, OSError)):
        FencedOwner(root, pins, clock=time.monotonic)
    with pytest.raises(FileExistsError):
        initialize(root)
    assert (p.read_bytes() if p.exists() else None) == before
    if fault == "symlink":
        assert p.is_symlink()


@pytest.mark.parametrize("release_at", [1, 2, 3])
def test_release_during_stage_cannot_acknowledge_commit(tmp_path: Path, release_at: int) -> None:
    root = tmp_path / "owner"
    initialize(root)
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: key.public_key().public_bytes_raw() for w, key in keys.items()}
    first = FencedOwner(root, pins, clock=time.monotonic)
    successor: list[FencedOwner] = []

    def start(owner: "FencedOwner", generation: int, site: str) -> str:
        nonce = owner.begin(generation)
        ready = {s: s == site for s in SITES}
        for w in ("home", "moscow"):
            owner.record(nonce, w, ready, keys[w].sign(statement(w, generation, nonce, ready)))
        return nonce

    seen: list[str] = []

    def stage(_: object, kind: str) -> "tuple[str, ...]":
        seen.append(kind)
        if len(seen) == release_at:
            first.close()
            second = FencedOwner(root, pins, clock=time.monotonic)
            successor.append(second)
            assert second.commit(
                start(second, 84, "moscow"),
                0,
                lambda _, t: ('"84"',) if t == "TXT" else (SITES["moscow"],),
            )
        return ('"83"',) if kind == "TXT" else (SITES["home"],)

    try:
        with pytest.raises(ValueError, match="OWNER_CLOSED"):
            first.commit(start(first, 83, "home"), 0, stage)
        assert len(seen) == release_at
        current = successor[0].current()
        assert current is not None
        assert current.site == "moscow"
    finally:
        first.close()
        for owner in successor:
            owner.close()


def test_fork_cannot_use_inherited_lock_or_grant(tmp_path: Path) -> None:
    root = tmp_path / "owner"
    initialize(root)
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: key.public_key().public_bytes_raw() for w, key in keys.items()}
    owner = FencedOwner(root, pins, clock=time.monotonic)
    nonce = owner.begin(83)
    ready = {s: s == "home" for s in SITES}
    for w in ("home", "moscow"):
        owner.record(nonce, w, ready, keys[w].sign(statement(w, 83, nonce, ready)))
    assert owner.commit(nonce, 0, lambda _, kind: ('"83"',) if kind == "TXT" else (SITES["home"],))
    pending = owner.begin(83)
    floor = (root / "floor").read_bytes()

    def inherited() -> None:
        for action in (
            owner.current,
            lambda: owner.begin(84),
            lambda: owner.record(pending, "home", ready, b""),
            lambda: owner.commit(
                pending, 0, lambda *_: cast("tuple[str, ...]", pytest.fail("unexpected read"))
            ),
        ):
            with pytest.raises(ValueError, match="OWNER_PROCESS_CHANGED"):
                action()
        owner.close()
        with pytest.raises(BlockingIOError):
            FencedOwner(root, pins, clock=time.monotonic)

    child = mp.get_context("fork").Process(target=inherited)
    try:
        child.start()
        child.join(5)
        assert child.exitcode is not None
        assert child.exitcode == 0
        assert (root / "floor").read_bytes() == floor
        inherited_lease = owner.current()
        assert inherited_lease is not None
        assert inherited_lease.site == "home"
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        owner.close()
    second = FencedOwner(root, pins, clock=time.monotonic)
    try:
        assert second.current() is None
        assert second.begin(84)
    finally:
        second.close()


def test_idle_fork_does_not_delay_takeover(tmp_path: Path) -> None:
    root = tmp_path / "owner"
    initialize(root)
    pins = {
        w: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for w in SITES
    }
    owner = FencedOwner(root, pins, clock=time.monotonic)
    owner.begin(83)
    ctx = mp.get_context("fork")
    ready, release = ctx.Event(), ctx.Event()

    def idle() -> None:
        ready.set()
        assert release.wait(8)

    child = ctx.Process(target=idle)
    try:
        child.start()
        assert ready.wait(3)
        with pytest.raises(BlockingIOError):
            FencedOwner(root, pins, clock=time.monotonic)
        owner.close()
        successor = FencedOwner(root, pins, clock=time.monotonic)
        try:
            assert child.is_alive()
            assert successor.current() is None
            with pytest.raises(ValueError, match="STALE"):
                successor.begin(83)
            assert successor.begin(84)
        finally:
            successor.close()
    finally:
        release.set()
        child.join(4)
        if child.is_alive():
            child.kill()
            child.join()
        owner.close()
    assert child.exitcode == 0


@pytest.mark.parametrize("explicit_close", [False, True])
def test_collected_owner_releases_only_its_own_descriptor(
    tmp_path: Path, *, explicit_close: bool
) -> None:
    root = tmp_path / "owner"
    initialize(root)
    pins = {
        w: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for w in SITES
    }
    first = FencedOwner(root, pins, clock=time.monotonic)
    first.begin(83)
    previous = ref(first)
    second: FencedOwner | None = None
    try:
        if explicit_close:
            first.close()
            second = FencedOwner(root, pins, clock=time.monotonic)
        del first
        gc.collect()
        assert previous() is None
        if second is None:
            second = FencedOwner(root, pins, clock=time.monotonic)
        with pytest.raises(BlockingIOError):
            FencedOwner(root, pins, clock=time.monotonic)
        assert second.current() is None
        with pytest.raises(ValueError, match="STALE"):
            second.begin(83)
        assert second.begin(84)
    finally:
        if second is not None:
            second.close()


def test_floor_replace_cannot_cross_directory_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "owner"
    moved = tmp_path / "displaced"
    initialize(root)
    pins = {
        w: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for w in SITES
    }
    first = FencedOwner(root, pins, clock=time.monotonic)
    first.begin(83)
    replace = os.replace
    original = (root / "floor").read_bytes()
    replacement: list[bytes] = []

    def swap(
        src: "os.PathLike[str] | str",
        dst: "os.PathLike[str] | str",
        **kwargs: int,
    ) -> None:
        """Displace the directory between the type check and the atom floor replace."""
        root.rename(moved)
        initialize(root)
        replacement.append((root / "floor").read_bytes())
        replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", swap)
    with pytest.raises(ValueError, match="OWNER_DIRECTORY_CHANGED"):
        first.begin(84)
    assert (root / "floor").read_bytes() == replacement[0]
    assert (moved / "floor").read_bytes() != original
    with pytest.raises(ValueError, match="OWNER_CLOSED"):
        first.current()


@pytest.mark.parametrize("during_read", [False, True])
def test_live_floor_rollback_is_not_repaired(tmp_path: Path, *, during_read: bool) -> None:
    root = tmp_path / "owner"
    initialize(root)
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: key.public_key().public_bytes_raw() for w, key in keys.items()}
    owner = FencedOwner(root, pins, clock=time.monotonic)
    owner.begin(83)
    floor = root / "floor"
    old = floor.read_bytes()
    nonce = owner.begin(84)
    ready = {s: s == "moscow" for s in SITES}
    for w in ("home", "moscow"):
        owner.record(nonce, w, ready, keys[w].sign(statement(w, 84, nonce, ready)))

    def read(_: object, kind: str) -> "tuple[str, ...]":
        if kind == "A":
            floor.write_bytes(old)
            return (SITES["moscow"],)
        return ('"84"',)

    def rollback() -> None:
        if during_read:
            owner.commit(nonce, 0, read)
        else:
            floor.write_bytes(old)
            owner.begin(85)

    with pytest.raises(ValueError, match="LOCAL_FLOOR_DRIFT"):
        rollback()
    assert floor.read_bytes() == old
    with pytest.raises(ValueError, match="OWNER_CLOSED"):
        owner.current()
