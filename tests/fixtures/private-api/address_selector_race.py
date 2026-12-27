"""One loopback destination, distinct immutable CoreDNS responders; namespace rehearsal only.

The isolated namespace owns its nonzero conntrack marks, assigned once on
NAT flow creation and never restamped on an established flow. Old sockets
held idle through a switch read no queued query or stale reply: nothing is
mistaken for a fresh result.
"""

from __future__ import annotations

import errno
import json
import multiprocessing as mp
import os
import secrets
import signal
import socket
import stat
import struct
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from multiprocessing.connection import Connection
    from multiprocessing.process import BaseProcess

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from kernel_expiry import PORT, dig, nft, require_private_netns
from late_kernel_vote import TABLE, admission, window
from renewal_wire import QUESTION
from selector_cas import create_marker, held_transaction, marker, reject_stale
from selector_race import race_batches

from tools.private_api_dns.flow_mark import reserve_mark
from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.shadow import NAME, SITES
from tools.private_api_dns.signed_source_trial import admit_stage
from tools.private_api_dns.witness_round import WitnessRound
from tools.private_api_dns.witness_statement import statement

ENDS = {"home": "127.0.0.2", "moscow": "127.0.0.3", "nl": "127.0.0.4"}
MAX_FLOW_EPOCH = 0xFFFFFFFF
PREARM_WINDOW_SECONDS = 60
FINAL_STEP = 2
INTENT_MAX_BYTES = 1024
MAX_UDP_ANSWER_BYTES = 512
WRONG_STAGE_OFFSET = 8
INITIAL_DNS_RETRY_SECONDS = 5
RETRY_SLEEP_SECONDS = 0.1


def select(
    old: str,
    tag: str,
    site: str,
    epoch: int,
    *,
    client_port: int = PORT,
) -> str:
    """Render one full address-selector nftscript for the tagged epoch."""
    if type(epoch) is not int or not 1 <= epoch <= MAX_FLOW_EPOCH:
        msg = "INVALID_FLOW_EPOCH"
        raise ValueError(msg)
    lines = [
        f"delete set {TABLE} {marker(old)}",
        create_marker(tag),
        admission(tag),
        f"flush chain {TABLE} route",
        f"flush chain {TABLE} out",
    ]
    for proto in ("udp", "tcp"):
        lines.extend(
            [
                f"add rule {TABLE} route ip daddr 127.0.0.1 {proto} dport {client_port} "
                f"ct mark set {epoch} dnat ip to {ENDS[site]}:{PORT}",
                f"add rule {TABLE} out ct direction reply ct mark {epoch} "
                f"ct reply ip saddr {ENDS[site]} {proto} sport @w_{tag} {proto} "
                f"sport @a_{tag} accept",
                f"add rule {TABLE} out {proto} sport {PORT} drop",
            ]
        )
    return "\n".join(lines)


def signed_batch(
    round_: WitnessRound,
    port: int,
    query: Callable[[int, str], tuple[str, ...]],
    directory: Path,
    epoch: int,
    previous: str,
    target: str,
    clock: Callable[[], float],
) -> str:
    """Prepare only: the manager must already own the target's expiring window."""
    grant = admit_stage(round_, port, query)
    if grant is None:
        msg = "NO_STAGED_QUORUM"
        raise ValueError(msg)
    mark = reserve_mark(directory, epoch)
    batch = select(previous, target, grant.site, mark)
    if not grant.serves(round_.generation, (SITES[grant.site],), clock()):
        msg = "EXPIRED_AFTER_RESERVATION"
        raise ValueError(msg)
    return batch


def start_bound_round(
    previous: str,
    directory: Path,
    epoch: int,
    generation: int,
    pins: Mapping[str, bytes],
    clock: Callable[[], float],
    apply: Callable[[str], None],
) -> tuple[
    str,
    Callable[[str, dict[str, bool], bytes], None],
    Callable[[int, Callable[[int, str], tuple[str, ...]]], str],
]:
    """Pre-arm exclusively, then expose only the nonce, report sink and bound finish."""
    marker(previous)
    target = secrets.token_hex(8)
    if target == previous:
        msg = "SELECTOR_TOKEN_REUSE"
        raise ValueError(msg)
    start = clock()
    apply(window(target, PREARM_WINDOW_SECONDS).replace("add set ", "create set "))
    round_ = WitnessRound(generation, pins, clock)

    def finish(port: int, query: Callable[[int, str], tuple[str, ...]]) -> str:
        batch = signed_batch(round_, port, query, directory, epoch, previous, target, clock)
        if not 0 <= clock() - start < PREARM_WINDOW_SECONDS:
            msg = "PREARM_WINDOW_EXPIRED"
            raise ValueError(msg)
        return batch

    return round_.nonce, round_.record, finish


def signed_step(
    site: str,
    step: int,
    previous: str,
    directory: Path,
    keys: Mapping[str, Ed25519PrivateKey],
    link: Connection[object, object],
    before: bool,
    delayed: bool,
    single: bool = False,
) -> None:
    """Disposable child manager with synthetic regional signers and real loopback."""
    pins = {w: key.public_key().public_bytes_raw() for w, key in keys.items()}
    generation = 83 + step
    if step:
        try:
            reserve_mark(directory, generation - 1)
        except FileExistsError:
            pass
        else:
            msg = "PREDECESSOR_MARK_REUSED"
            raise RuntimeError(msg)

    def challenge() -> Callable[[int, Callable[[int, str], tuple[str, ...]]], str]:
        nonce, record, finish = start_bound_round(
            previous, directory, generation, generation, pins, time.monotonic, nft
        )
        ready = {s: s == site for s in SITES}
        for witness in ("home",) if single else ("home", "moscow"):
            record(
                witness,
                ready,
                keys[witness].sign(statement(witness, generation, nonce, ready)),
            )

        return finish

    finish = challenge()

    def readback(port: int, kind: str) -> tuple[str, ...]:
        return tuple(
            sp.check_output(
                ["./stage_readback", str(port), kind], text=True, timeout=2
            ).splitlines()
        )

    stage_port = PORT + step + 1
    try:
        finish(PORT + (step + 1) % 3 + 1, readback)
    except ValueError as exc:
        if str(exc) != "STAGE_GENERATION_MISMATCH":
            raise
    else:
        msg = "WRONG_STAGE_GENERATION_ADMITTED"
        raise AssertionError(msg)

    try:
        finish(stage_port, readback)
    except ValueError as exc:
        if str(exc) != "ROUND_CLOSED_OR_EXPIRED":
            raise
    else:
        msg = "FAILED_STAGE_NONCE_REUSED"
        raise AssertionError(msg)
    finish = challenge()
    if single:
        try:
            finish(stage_port, readback)
        except ValueError as exc:
            if str(exc) != "NO_STAGED_QUORUM":
                raise
            link.send("no-quorum")
            return
        msg = "SINGLE_WITNESS_ADMITTED"
        raise RuntimeError(msg)
    try:
        finish(stage_port + WRONG_STAGE_OFFSET, readback)
    except ValueError as exc:
        if str(exc) != "NO_STAGED_QUORUM":
            raise
    else:
        msg = "WRONG_STAGE_ADDRESS_ADMITTED"
        raise AssertionError(msg)
    assert not (directory / f"mark-{generation:08x}").exists()
    finish = challenge()
    batch = finish(stage_port, readback)
    target = batch.split("create set " + TABLE + " owner_", 1)[1][:16]
    if step == 1:
        persist_intent(directory, "pending", previous, target)
        if delayed:
            link.send(batch)
        if before or delayed:
            os.kill(os.getpid(), signal.SIGKILL)
    nft(batch)
    if step == 1:
        os.kill(os.getpid(), signal.SIGKILL)
    link.send(target)


def namespace_identity() -> list[str]:
    """Bind trial receipts to this Linux boot and socket network namespace."""
    with socket.socket(type=socket.SOCK_DGRAM) as sock:
        cookie = sock.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_NETNS_COOKIE", 71), 8)
    return [Path("/proc/sys/kernel/random/boot_id").read_text().strip(), cookie.hex()]


def persist_intent(directory: Path, name: str, previous: str, target: str) -> None:
    """Publish an exclusive intent before allowing its one-shot transaction."""
    with (directory / name).open("x") as out:
        json.dump([name, namespace_identity(), previous, target], out)
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_intent(directory: Path, name: str) -> list[object]:
    """Never follow a substituted slot, block on a FIFO or parse unbounded input."""
    if name not in {"pending", "withdrawal"}:
        msg = "INVALID_INTENT_SLOT"
        raise ValueError(msg)
    fd = os.open(directory / name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            msg = "REGULAR_INTENT_REQUIRED"
            raise ValueError(msg)
        with os.fdopen(fd, "rb", closefd=False) as inp:
            raw = inp.read(INTENT_MAX_BYTES + 1)
        if len(raw) > INTENT_MAX_BYTES:
            msg = "OVERSIZE_INTENT"
            raise ValueError(msg)
        return cast("list[object]", json.loads(raw))
    finally:
        os.close(fd)


def snapshot(
    ctx: mp.context.ForkContext,
    directory: Path,
    send: Connection[object, object],
    recv: Connection[object, object],
    name: str = "pending",
) -> str | None:
    """Observe this round's commit through its own short-lived child and pipe."""
    observer: BaseProcess = ctx.Process(
        target=observe_commit,
        args=(directory, send, name),
    )
    observer.start()
    observer.join(4)
    if observer.is_alive():
        observer.kill()
        observer.join()
    assert observer.exitcode == 0
    assert recv.poll(1)
    return cast("str | None", recv.recv())


def observe_commit(
    directory: Path, link: Connection[object, object] | None, name: str = "pending"
) -> None:
    """Read one kernel table snapshot, never replay the interrupted transaction."""
    kind, identity, previous, target = read_intent(directory, name)
    assert isinstance(kind, str)
    assert isinstance(previous, str)
    assert isinstance(target, str)
    if kind != name:
        msg = "INTENT_KIND_MISMATCH"
        raise ValueError(msg)
    if identity != namespace_identity():
        msg = "INTENT_NAMESPACE_MISMATCH"
        raise ValueError(msg)
    if marker(previous) == marker(target):
        msg = "INVALID_INTENT"
        raise ValueError(msg)
    assert link is not None
    rows = json.loads(sp.check_output(["nft", "-j", "list", "table", *TABLE.split()]))["nftables"]
    owners = [
        row["set"]["name"]
        for row in rows
        if "set" in row and row["set"]["name"].startswith("owner_")
    ]
    if owners == [marker(previous)]:
        link.send(None)
        return
    if owners != [marker(target)]:
        msg = "COMMIT_NOT_CONFIRMED"
        raise ValueError(msg)
    link.send(target)


def wrong_namespace(directory: Path) -> None:
    """Even a copied owner marker in another netns must not confirm withdrawal."""
    import sys

    assert {name for _, name in socket.if_nameindex()} == {"lo"}
    _, identity, _, target = read_intent(directory, "withdrawal")
    assert isinstance(target, str)
    assert isinstance(identity, list)
    assert identity != namespace_identity()
    nft(f"add table {TABLE}\n" + create_marker(target))
    try:
        observe_commit(directory, None, "withdrawal")
    except ValueError as exc:
        if str(exc) != "INTENT_NAMESPACE_MISMATCH":
            raise
    else:
        sys.exit("COPIED_MARKER_ACCEPTED")


def unavailable_journal(directory: Path) -> None:
    """Leave the kernel untouched and require independent intent evidence."""
    with tempfile.TemporaryDirectory(dir=directory) as work:
        view = Path(work)
        slot = view / "withdrawal"
        for content, error in (
            (None, FileNotFoundError),
            (b"[", json.JSONDecodeError),
            ((directory / "pending").read_bytes(), ValueError),
        ):
            if content is not None:
                slot.write_bytes(content)
            try:
                observe_commit(view, None, "withdrawal")
            except error as exc:
                if error is ValueError and str(exc) != "INTENT_KIND_MISMATCH":
                    raise
            else:
                msg = "INVALID_JOURNAL_ACCEPTED"
                raise AssertionError(msg)
            assert (slot.read_bytes() if slot.exists() else None) == content
        slot.unlink()
        slot.symlink_to(directory / "withdrawal")
        try:
            observe_commit(view, None, "withdrawal")
        except OSError as exc:
            assert exc.errno == errno.ELOOP
            assert slot.is_symlink()
        else:
            msg = "SYMLINK_ACCEPTED"
            raise AssertionError(msg)
        slot.unlink()
        os.mkfifo(slot, 0o600)
        try:
            observe_commit(view, None, "withdrawal")
        except ValueError as exc:
            assert str(exc) == "REGULAR_INTENT_REQUIRED"
            assert slot.is_fifo()
        else:
            msg = "FIFO_ACCEPTED"
            raise AssertionError(msg)
        slot.unlink()
        valid = (directory / "withdrawal").read_bytes()
        assert len(valid) <= INTENT_MAX_BYTES
        boundary = valid.ljust(INTENT_MAX_BYTES, b" ")
        slot.write_bytes(boundary)
        assert read_intent(view, "withdrawal") == json.loads(valid)
        slot.write_bytes(boundary + b" ")
        try:
            observe_commit(view, None, "withdrawal")
        except ValueError as exc:
            assert str(exc) == "OVERSIZE_INTENT"
        else:
            msg = "OVERSIZE_INTENT_ACCEPTED"
            raise AssertionError(msg)


def withdrawal_batch(previous: str, target: str) -> str:
    """Render the one-shot withdrawal nftscript that supplants the old owner."""
    return "\n".join(
        (
            f"delete set {TABLE} {marker(previous)}",
            create_marker(target),
            f"flush chain {TABLE} out",
            f"add rule {TABLE} out udp sport {PORT} drop",
            f"add rule {TABLE} out tcp sport {PORT} drop",
        )
    )


def interrupted_withdrawal(directory: Path, previous: str) -> None:
    """Keep the new token local to the writer until its intent is durable."""
    target = secrets.token_hex(8)
    persist_intent(directory, "withdrawal", previous, target)
    nft(withdrawal_batch(previous, target))
    os.kill(os.getpid(), signal.SIGKILL)


def held_query(s: socket.socket) -> bytes:
    """Exchange one framed ID query over the held TCP flow and read its answer."""
    q = struct.pack("!6H", 171, 256, 1, 0, 0, 0) + QUESTION
    s.sendall(struct.pack("!H", len(q)) + q)

    def read(n: int) -> bytes:
        data = b""
        while len(data) < n:
            part = s.recv(n - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    return read(struct.unpack("!H", read(2))[0])


def main(
    *,
    signed: bool = False,
    before: bool = False,
    delayed: bool = False,
    cancel_first: bool = False,
) -> None:
    """Run the full selector race rehearsal in the isolated namespace.

    Covers the three-site handoff (Home, Moscow, NL) back to Home: conntrack
    marks are owned by the namespace, assigned once on NAT flow creation and
    never restamped on an established flow. Both old sockets stay idle
    throughout the intermediate sites, so no queued query or pre-switch reply
    is mistaken for a fresh result.
    """
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\n"
        f"add chain {TABLE} route {{ type nat hook output priority dstnat; policy accept; }}\n"
        f"add chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(prev)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\n"
        f"add rule {TABLE} out tcp sport {PORT} drop"
    )
    with tempfile.TemporaryDirectory() as work:
        procs: list[sp.Popen[bytes]] = []
        counts: dict[str, int] = dict.fromkeys(ENDS, 0)
        try:
            sequence: tuple[str, ...] = (
                ("home", "moscow", "home") if cancel_first else ("home", "moscow", "nl", "home")
            )
            for site in dict.fromkeys(sequence):
                ip = ENDS[site]
                cfg = Path(work) / site
                config = corefile(site, PORT).replace("bind 127.0.0.1", f"bind {ip}")
                if signed:
                    sites = list(dict.fromkeys(sequence))
                    for step, staged in enumerate(sequence):
                        wrong_site = sites[(sites.index(staged) + 1) % len(sites)]
                        if site not in (staged, wrong_site):
                            continue
                        stage_port = PORT + step + 1 + (0 if staged == site else WRONG_STAGE_OFFSET)
                        config += f"""{NAME}:{stage_port} {{
 bind 127.0.0.1
 hosts {{
 {SITES[site]} {NAME}
 fallthrough
 }}
 template IN TXT {{
 answer "{NAME}. 0 IN TXT \\"{83 + step}\\""
 }}
}}
"""
                cfg.write_text(config)
                procs.append(sp.Popen(["coredns", "-conf", cfg]))
            time.sleep(0.5)
            assert all(p.poll() is None for p in procs)
            from itertools import count

            epochs = count(1)
            keys: dict[str, Ed25519PrivateKey] = (
                {w: Ed25519PrivateKey.generate() for w in SITES} if signed else {}
            )
            with (
                socket.socket(type=socket.SOCK_STREAM) as held,
                socket.socket(type=socket.SOCK_DGRAM) as udp,
            ):
                q = struct.pack("!6H", 81, 256, 1, 0, 0, 0) + QUESTION
                for step, site in enumerate(sequence):
                    tag: str | None = secrets.token_hex(8)
                    if signed:
                        ctx: mp.context.ForkContext = mp.get_context("fork")
                        with ExitStack() as stack:
                            recv, send = ctx.Pipe(duplex=False)
                            stack.callback(recv.close)
                            stack.callback(send.close)
                            child: BaseProcess = ctx.Process(
                                target=signed_step,
                                args=(
                                    site,
                                    step,
                                    prev,
                                    Path(work),
                                    keys,
                                    send,
                                    before,
                                    delayed,
                                ),
                            )
                            child.start()
                            child.join(8)
                            if child.is_alive():
                                child.kill()
                                child.join()
                            if step == 1:
                                assert child.exitcode == -signal.SIGKILL
                                pending: sp.Popen[str] | None = None
                                if delayed:
                                    assert recv.poll(1)
                                    pending = stack.enter_context(
                                        held_transaction(cast("str", recv.recv()))
                                    )
                                assert not recv.poll()

                                if delayed:
                                    assert snapshot(ctx, Path(work), send, recv) is None
                                    assert all(
                                        dig(PORT, tcp=tcp, expected=SITES["home"])
                                        for tcp in (False, True)
                                    )
                                    if cancel_first:
                                        writer: BaseProcess = ctx.Process(
                                            target=interrupted_withdrawal,
                                            args=(Path(work), prev),
                                        )
                                        writer.start()
                                        writer.join(5)
                                        if writer.is_alive():
                                            writer.kill()
                                            writer.join()
                                            msg = "WITHDRAWAL_DID_NOT_FINISH"
                                            raise TimeoutError(msg)
                                        assert writer.exitcode == -signal.SIGKILL
                                        assert not recv.poll()
                                        import sys

                                        sp.run(
                                            [
                                                "unshare",
                                                "-n",
                                                sys.executable,
                                                __file__,
                                                "--namespace-negative",
                                                work,
                                            ],
                                            check=True,
                                            timeout=4,
                                        )
                                        probe: BaseProcess = ctx.Process(
                                            target=unavailable_journal,
                                            args=(Path(work),),
                                        )
                                        probe.start()
                                        probe.join(4)
                                        if probe.is_alive():
                                            probe.kill()
                                            probe.join()
                                        assert probe.exitcode == 0
                                        withdrawn = snapshot(
                                            ctx, Path(work), send, recv, "withdrawal"
                                        )
                                        assert withdrawn is not None
                                        assert pending is not None
                                        reject_stale(pending, prev)
                                        assert all(p.poll() is None for p in procs)
                                        assert not any(
                                            dig(PORT, tcp=tcp, expected=SITES[s])
                                            for tcp in (False, True)
                                            for s in ENDS
                                        )
                                        print(
                                            "Withdrawal won: delayed submission "
                                            "rejected, neither candidate A sampled",
                                            flush=True,
                                        )
                                        resubmit: BaseProcess = ctx.Process(
                                            target=signed_step,
                                            args=(
                                                "home",
                                                2,
                                                withdrawn,
                                                Path(work),
                                                keys,
                                                send,
                                                False,
                                                False,
                                                True,
                                            ),
                                        )
                                        resubmit.start()
                                        resubmit.join(5)
                                        if resubmit.is_alive():
                                            resubmit.kill()
                                            resubmit.join()
                                        assert resubmit.exitcode == 0
                                        assert recv.poll(1)
                                        assert recv.recv() == "no-quorum"
                                        assert not (Path(work) / "mark-00000055").exists()
                                        assert not any(
                                            dig(PORT, tcp=tcp, expected=SITES[s])
                                            for tcp in (False, True)
                                            for s in ENDS
                                        )
                                        prev = withdrawn
                                        continue
                                    stale_withdrawal = stack.enter_context(
                                        held_transaction(
                                            withdrawal_batch(prev, secrets.token_hex(8))
                                        )
                                    )
                                    assert pending is not None
                                    os.kill(pending.pid, signal.SIGCONT)
                                    assert pending.wait(timeout=3) == 0
                                    reject_stale(stale_withdrawal, prev)
                                tag = snapshot(ctx, Path(work), send, recv)
                            else:
                                assert child.exitcode == 0
                                assert recv.poll(1)
                                tag = cast("str | None", recv.recv())
                            if step == 1 and before:
                                assert tag is None
                                assert (Path(work) / "mark-00000054").is_file()
                                assert all(
                                    dig(PORT, tcp=tcp, expected=SITES["home"])
                                    for tcp in (False, True)
                                )
                                print(
                                    "Unconfirmed Moscow intent; original Home "
                                    "answers on UDP/TCP; no replay",
                                    flush=True,
                                )
                                return
                    else:
                        assert tag is not None
                        nft(window(tag, 30) + "\n" + select(prev, tag, site, next(epochs)))
                    assert tag is not None
                    prev = tag
                    if step == 0:
                        end = time.monotonic() + INITIAL_DNS_RETRY_SECONDS
                        while not dig(PORT, expected=SITES[site]):
                            assert all(p.poll() is None for p in procs)
                            if time.monotonic() >= end:
                                msg = "INITIAL_DNS_NOT_READY"
                                raise RuntimeError(msg)
                            time.sleep(RETRY_SLEEP_SECONDS)
                    assert dig(PORT, expected=SITES[site])
                    assert dig(PORT, tcp=True, expected=SITES[site])
                    if step == 0:
                        for sock in (held, udp):
                            sock.settimeout(0.7)
                            sock.connect(("127.0.0.1", PORT))
                        assert held_query(held).endswith(socket.inet_aton(SITES["home"]))
                        udp.send(q)
                        assert udp.recv(MAX_UDP_ANSWER_BYTES).endswith(
                            socket.inet_aton(SITES["home"])
                        )
                    elif step == len(sequence) - 1:
                        for sock in (held, udp):
                            try:
                                if sock is held:
                                    held_query(sock)
                                else:
                                    udp.send(q)
                                    udp.recv(MAX_UDP_ANSWER_BYTES)
                            except (TimeoutError, EOFError, ConnectionError):
                                pass
                            else:
                                msg = "OLD_HOME_FLOW_REVIVED"
                                raise RuntimeError(msg)
            print(
                (
                    "Home -> withdrawn -> Home"
                    if cancel_first
                    else " -> ".join(s.title() for s in sequence)
                )
                + ": old TCP and UDP flows denied on return; fresh flows served Home",
                flush=True,
            )
            if signed:
                return
            for _ in range(12):
                tags = [secrets.token_hex(8) for _ in ENDS]
                nft("\n".join(window(t, 30) for t in tags))
                i = race_batches(
                    prev,
                    [select(prev, t, s, next(epochs)) for t, s in zip(tags, ENDS, strict=True)],
                )
                win = list(ENDS)[i]
                counts[win] += 1
                prev = tags[i]
                assert dig(PORT, expected=SITES[win])
                assert dig(PORT, tcp=True, expected=SITES[win])
                sets = sp.check_output(["nft", "list", "table", *TABLE.split()], text=True)
                assert all(marker(t) not in sets for j, t in enumerate(tags) if j != i)
            print(
                "winning addresses on fresh UDP/TCP after selector races:",
                counts,
                flush=True,
            )
        finally:
            for p in procs:
                p.terminate()
                p.wait(timeout=4)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--signed-restart", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--before-commit", action="store_true")
    mode.add_argument("--delayed-commit", action="store_true")
    mode.add_argument("--cancel-first", action="store_true")
    mode.add_argument("--namespace-negative", type=Path)
    args = parser.parse_args()
    if args.namespace_negative:
        require_private_netns()
        wrong_namespace(args.namespace_negative)
        raise SystemExit(0)
    main(
        signed=args.signed_restart
        or args.before_commit
        or args.delayed_commit
        or args.cancel_first,
        before=args.before_commit,
        delayed=args.delayed_commit or args.cancel_first,
        cancel_first=args.cancel_first,
    )
