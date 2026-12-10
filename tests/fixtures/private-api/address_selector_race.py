"""One loopback destination, distinct immutable CoreDNS responders; namespace rehearsal only."""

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

from cryptography.hazmat.primitives import serialization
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
from tools.private_api_dns.witness_round import WitnessRound, statement

ENDS = {"home": "127.0.0.2", "moscow": "127.0.0.3", "nl": "127.0.0.4"}


def select(old, tag, site, epoch, *, client_port=PORT):
    if type(epoch) is not int or not 1 <= epoch <= 0xFFFFFFFF:
        raise ValueError("INVALID_FLOW_EPOCH")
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
                f"add rule {TABLE} route ip daddr 127.0.0.1 {proto} dport {client_port} ct mark set {epoch} dnat ip to {ENDS[site]}:{PORT}",
                f"add rule {TABLE} out ct direction reply ct mark {epoch} ct reply ip saddr {ENDS[site]} {proto} sport @w_{tag} {proto} sport @a_{tag} accept",
                f"add rule {TABLE} out {proto} sport {PORT} drop",
            ]
        )
    return "\n".join(lines)


def signed_batch(round_, port, query, directory, epoch, previous, target, clock):
    """Prepare only: the manager must already own the target's expiring window."""
    grant = admit_stage(round_, port, query)
    if grant is None:
        raise ValueError("NO_STAGED_QUORUM")
    mark = reserve_mark(directory, epoch)
    batch = select(previous, target, grant.site, mark)
    if not grant.serves(round_.generation, (SITES[grant.site],), clock()):
        raise ValueError("EXPIRED_AFTER_RESERVATION")
    return batch


def start_bound_round(previous, directory, epoch, generation, pins, clock, apply):
    """Pre-arm exclusively, then expose only the nonce, report sink and bound finish."""
    marker(previous)
    target = secrets.token_hex(8)
    if target == previous:
        raise ValueError("SELECTOR_TOKEN_REUSE")
    start = clock()
    apply(window(target, 60).replace("add set ", "create set "))
    round_ = WitnessRound(generation, pins, clock)

    def finish(port, query):
        batch = signed_batch(
            round_, port, query, directory, epoch, previous, target, clock
        )
        if not 0 <= clock() - start < 60:
            raise ValueError("PREARM_WINDOW_EXPIRED")
        return batch

    return round_.nonce, round_.record, finish


def signed_step(
    site, step, previous, directory, keys, link, before, delayed, single=False
):
    """Disposable child manager, with synthetic regional signers and real loopback stage readback."""
    pins = {w: key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw) for w, key in keys.items()}
    generation = 83 + step
    if step:
        try:
            reserve_mark(directory, generation - 1)
        except FileExistsError:
            pass
        else:
            raise RuntimeError("PREDECESSOR_MARK_REUSED")

    def challenge():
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

    def readback(port, kind):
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
        raise AssertionError("WRONG_STAGE_GENERATION_ADMITTED")

    try:
        finish(stage_port, readback)
    except ValueError as exc:
        if str(exc) != "ROUND_CLOSED_OR_EXPIRED":
            raise
    else:
        raise AssertionError("FAILED_STAGE_NONCE_REUSED")
    finish = challenge()
    if single:
        try:
            finish(stage_port, readback)
        except ValueError as exc:
            if str(exc) != "NO_STAGED_QUORUM":
                raise
            link.send("no-quorum")
            return
        raise RuntimeError("SINGLE_WITNESS_ADMITTED")
    try:
        finish(stage_port + 8, readback)
    except ValueError as exc:
        if str(exc) != "NO_STAGED_QUORUM":
            raise
    else:
        raise AssertionError("WRONG_STAGE_ADDRESS_ADMITTED")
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


def namespace_identity():
    """Bind trial receipts to this Linux boot and socket network namespace."""
    with socket.socket(type=socket.SOCK_DGRAM) as sock:
        cookie = sock.getsockopt(
            socket.SOL_SOCKET, getattr(socket, "SO_NETNS_COOKIE", 71), 8
        )
    return [Path("/proc/sys/kernel/random/boot_id").read_text().strip(), cookie.hex()]


def persist_intent(directory, name, previous, target):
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


def read_intent(directory, name):
    """Never follow a substituted slot, block on a FIFO or parse unbounded input."""
    if name not in {"pending", "withdrawal"}:
        raise ValueError("INVALID_INTENT_SLOT")
    fd = os.open(directory / name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("REGULAR_INTENT_REQUIRED")
        with os.fdopen(fd, "rb", closefd=False) as inp:
            raw = inp.read(1025)
        if len(raw) > 1024:
            raise ValueError("OVERSIZE_INTENT")
        return json.loads(raw)
    finally:
        os.close(fd)


def observe_commit(directory, link, name="pending"):
    """Read one kernel table snapshot, never replay the interrupted transaction."""
    kind, identity, previous, target = read_intent(directory, name)
    if kind != name:
        raise ValueError("INTENT_KIND_MISMATCH")
    if identity != namespace_identity():
        raise ValueError("INTENT_NAMESPACE_MISMATCH")
    if marker(previous) == marker(target):
        raise ValueError("INVALID_INTENT")
    rows = json.loads(sp.check_output(["nft", "-j", "list", "table", *TABLE.split()]))[
        "nftables"
    ]
    owners = [
        row["set"]["name"]
        for row in rows
        if "set" in row and row["set"]["name"].startswith("owner_")
    ]
    if owners == [marker(previous)]:
        link.send(None)
        return
    if owners != [marker(target)]:
        raise ValueError("COMMIT_NOT_CONFIRMED")
    link.send(target)


def wrong_namespace(directory):
    """Even a copied owner marker in another netns must not confirm withdrawal."""
    import sys

    assert {name for _, name in socket.if_nameindex()} == {"lo"}
    _, identity, _, target = read_intent(directory, "withdrawal")
    assert identity != namespace_identity()
    nft(f"add table {TABLE}\n" + create_marker(target))
    try:
        observe_commit(directory, None, "withdrawal")
    except ValueError as exc:
        if str(exc) != "INTENT_NAMESPACE_MISMATCH":
            raise
    else:
        sys.exit("COPIED_MARKER_ACCEPTED")


def unavailable_journal(directory):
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
                raise AssertionError("INVALID_JOURNAL_ACCEPTED")
            assert (slot.read_bytes() if slot.exists() else None) == content
        slot.unlink()
        slot.symlink_to(directory / "withdrawal")
        try:
            observe_commit(view, None, "withdrawal")
        except OSError as exc:
            assert exc.errno == errno.ELOOP and slot.is_symlink()
        else:
            raise AssertionError("SYMLINK_ACCEPTED")
        slot.unlink()
        os.mkfifo(slot, 0o600)
        try:
            observe_commit(view, None, "withdrawal")
        except ValueError as exc:
            assert str(exc) == "REGULAR_INTENT_REQUIRED" and slot.is_fifo()
        else:
            raise AssertionError("FIFO_ACCEPTED")
        slot.unlink()
        slot.write_bytes((directory / "withdrawal").read_bytes() + b" " * 1024)
        try:
            observe_commit(view, None, "withdrawal")
        except ValueError as exc:
            assert str(exc) == "OVERSIZE_INTENT"
        else:
            raise AssertionError("OVERSIZE_INTENT_ACCEPTED")


def withdrawal_batch(previous, target):
    return "\n".join(
        (
            f"delete set {TABLE} {marker(previous)}",
            create_marker(target),
            f"flush chain {TABLE} out",
            f"add rule {TABLE} out udp sport {PORT} drop",
            f"add rule {TABLE} out tcp sport {PORT} drop",
        )
    )


def interrupted_withdrawal(directory, previous):
    """Keep the new token local to the writer until its intent is durable."""
    target = secrets.token_hex(8)
    persist_intent(directory, "withdrawal", previous, target)
    nft(withdrawal_batch(previous, target))
    os.kill(os.getpid(), signal.SIGKILL)


def held_query(s):
    q = struct.pack("!6H", 171, 256, 1, 0, 0, 0) + QUESTION
    s.sendall(struct.pack("!H", len(q)) + q)

    def read(n):
        data = b""
        while len(data) < n:
            part = s.recv(n - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    return read(struct.unpack("!H", read(2))[0])


def main(*, signed=False, before=False, delayed=False, cancel_first=False):
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} route {{ type nat hook output priority -100; policy accept; }}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(prev)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\nadd rule {TABLE} out tcp sport {PORT} drop"
    )
    with tempfile.TemporaryDirectory() as work:
        procs = []
        counts = dict.fromkeys(ENDS, 0)
        try:
            sequence = ("home", "moscow", "home") if cancel_first else ("home", "moscow", "nl", "home")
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
                        stage_port = PORT + step + 1 + (0 if staged == site else 8)
                        config += f'''{NAME}:{stage_port} {{
 bind 127.0.0.1
 hosts {{
 {SITES[site]} {NAME}
 fallthrough
 }}
 template IN TXT {{
 answer "{NAME}. 0 IN TXT \\"{83 + step}\\""
 }}
}}
'''
                cfg.write_text(config)
                procs.append(sp.Popen(["coredns", "-conf", cfg]))
            time.sleep(0.5)
            assert all(p.poll() is None for p in procs)
            # Isolated namespace owns these nonzero conntrack marks. Assign once
            # on NAT flow creation, never restamp an established flow on selection.
            from itertools import count

            epochs = count(1)
            keys = {w: Ed25519PrivateKey.generate() for w in SITES} if signed else {}
            with (
                socket.socket(type=socket.SOCK_STREAM) as held,
                socket.socket(type=socket.SOCK_DGRAM) as udp,
            ):
                for step, site in enumerate(sequence):
                    tag = secrets.token_hex(8)
                    if signed:
                        ctx = mp.get_context("fork")
                        with ExitStack() as stack:
                            recv, send = ctx.Pipe(False)
                            stack.callback(recv.close)
                            stack.callback(send.close)
                            child = ctx.Process(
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
                                if delayed:
                                    assert recv.poll(1)
                                    pending = stack.enter_context(
                                        held_transaction(recv.recv())
                                    )
                                assert not recv.poll()

                                def snapshot(name="pending"):
                                    observer = ctx.Process(
                                        target=observe_commit,
                                        args=(Path(work), send, name),
                                    )
                                    observer.start()
                                    observer.join(4)
                                    if observer.is_alive():
                                        observer.kill()
                                        observer.join()
                                    assert observer.exitcode == 0 and recv.poll(1)
                                    return recv.recv()

                                if delayed:
                                    assert snapshot() is None
                                    assert all(
                                        dig(PORT, tcp, expected=SITES["home"])
                                        for tcp in (False, True)
                                    )
                                    if cancel_first:
                                        writer = ctx.Process(
                                            target=interrupted_withdrawal,
                                            args=(Path(work), prev),
                                        )
                                        writer.start()
                                        writer.join(5)
                                        if writer.is_alive():
                                            writer.kill()
                                            writer.join()
                                            raise TimeoutError(
                                                "WITHDRAWAL_DID_NOT_FINISH"
                                            )
                                        assert (
                                            writer.exitcode == -signal.SIGKILL
                                            and not recv.poll()
                                        )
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
                                        probe = ctx.Process(
                                            target=unavailable_journal,
                                            args=(Path(work),),
                                        )
                                        probe.start()
                                        probe.join(4)
                                        if probe.is_alive():
                                            probe.kill()
                                            probe.join()
                                        assert probe.exitcode == 0
                                        withdrawn = snapshot("withdrawal")
                                        assert withdrawn is not None
                                        reject_stale(pending, prev)
                                        assert all(p.poll() is None for p in procs)
                                        assert not any(
                                            dig(PORT, tcp, expected=SITES[s])
                                            for tcp in (False, True)
                                            for s in ENDS
                                        )
                                        print(
                                            "Withdrawal won: delayed submission rejected, neither candidate A sampled",
                                            flush=True,
                                        )
                                        probe = ctx.Process(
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
                                        probe.start()
                                        probe.join(5)
                                        if probe.is_alive():
                                            probe.kill()
                                            probe.join()
                                        assert (
                                            probe.exitcode == 0
                                            and recv.poll(1)
                                            and recv.recv() == "no-quorum"
                                        )
                                        assert not (
                                            Path(work) / "mark-00000055"
                                        ).exists()
                                        assert not any(
                                            dig(PORT, tcp, expected=SITES[s])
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
                                    os.kill(pending.pid, signal.SIGCONT)
                                    assert pending.wait(timeout=3) == 0
                                    reject_stale(stale_withdrawal, prev)
                                tag = snapshot()
                            else:
                                assert child.exitcode == 0 and recv.poll(1)
                                tag = recv.recv()
                            if step == 1 and before:
                                assert tag is None
                                assert (Path(work) / "mark-00000054").is_file()
                                assert all(
                                    dig(PORT, tcp, expected=SITES["home"])
                                    for tcp in (False, True)
                                )
                                print(
                                    "Unconfirmed Moscow intent; original Home answers on UDP/TCP; no replay",
                                    flush=True,
                                )
                                return
                    else:
                        nft(
                            window(tag, 30)
                            + "\n"
                            + select(prev, tag, site, next(epochs))
                        )
                    prev = tag
                    if step == 0:
                        end = time.monotonic() + 5
                        while not dig(PORT, expected=SITES[site]):
                            assert all(p.poll() is None for p in procs)
                            if time.monotonic() >= end:
                                raise RuntimeError("INITIAL_DNS_NOT_READY")
                            time.sleep(0.1)
                    assert dig(PORT, expected=SITES[site]) and dig(
                        PORT, True, expected=SITES[site]
                    )
                    if step == 0:
                        for sock in (held, udp):
                            sock.settimeout(0.7)
                            sock.connect(("127.0.0.1", PORT))
                        assert held_query(held).endswith(
                            socket.inet_aton(SITES["home"])
                        )
                        q = struct.pack("!6H", 81, 256, 1, 0, 0, 0) + QUESTION
                        udp.send(q)
                        assert udp.recv(512).endswith(socket.inet_aton(SITES["home"]))
                    elif step == len(sequence) - 1:
                        # Both old sockets were idle throughout Moscow: no queued
                        # query or pre-switch reply is mistaken for a fresh result.
                        for sock in (held, udp):
                            try:
                                if sock is held:
                                    held_query(sock)
                                else:
                                    udp.send(q)
                                    udp.recv(512)
                            except (TimeoutError, EOFError, ConnectionError):
                                pass
                            else:
                                raise RuntimeError("OLD_HOME_FLOW_REVIVED")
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
                    [
                        select(prev, t, s, next(epochs))
                        for t, s in zip(tags, ENDS, strict=True)
                    ],
                )
                win = list(ENDS)[i]
                counts[win] += 1
                prev = tags[i]
                assert dig(PORT, expected=SITES[win]) and dig(
                    PORT, True, expected=SITES[win]
                )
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
