"""One disposable Home loopback activation witness; no persistent proxy changes."""

import argparse
import csv
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import socket
import ssl
import struct
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, cast

from proxy_leaf_attestation import checks

if TYPE_CHECKING:
    from collections.abc import Iterator

SLOTS = ("socrat-0", "socrat-1", "socrat-5")
HELD_OK_STATUS = 200


class UnitProcess:
    """Transient user unit, bounded even if the SSH observer disappears."""

    def __init__(
        self,
        root: Path,
        cfg: Path,
        challenge: str,
        restart: bool = False,
        deny: bool = False,
    ) -> None:
        """Start one transient user unit via the reviewed systemd-run invocation."""
        self.deny = deny
        self.unit = "private-api-home-trial-" + challenge + ".service"
        self.ctl = ["systemctl", "--user"]
        self.pid = 0
        subprocess.run(
            [
                "systemd-run",
                "--user",
                "--quiet",
                *([] if deny else ["--collect"]),
                "--unit",
                self.unit,
                "--property=Type=exec",
                "--property=RuntimeMaxSec=45",
                "--property=TimeoutStopSec=3",
                "--property=Restart=" + ("on-failure" if restart else "no"),
                "--property=RestartSec=1",
                "--property=StartLimitIntervalSec=5min",
                "--property=StartLimitBurst=2",
                f"--property=ExecStartPre=/usr/bin/python3 -I {root}/recovery_start.py {root} home",
                f"--setenv=LD_LIBRARY_PATH={root}/pkg/usr/lib/x86_64-linux-gnu",
                root / "pkg/usr/sbin/haproxy",
                "-db",
                "-f",
                cfg,
            ],
            check=True,
            timeout=35,
        )
        try:
            self.pid = self.main_pid()
        except BaseException:
            self.kill()
            raise
        if self.pid <= 1:
            msg = "NO_UNIT_MAIN_PID"
            raise ValueError(msg)

    def crash_and_wait(self, deny: bool = False) -> None:
        """Kill the main pid and observe the reviewed restart outcome."""
        old = self.pid
        if self.main_pid() != old:
            msg = "UNIT_PID_DRIFT"
            raise ValueError(msg)
        subprocess.run(
            [*self.ctl, "kill", "--kill-whom=main", "--signal=SIGKILL", self.unit],
            check=True,
            timeout=4,
        )
        until = time.monotonic() + 15
        while time.monotonic() < until:
            if deny:
                props = dict(
                    line.split("=", 1)
                    for line in subprocess.check_output(
                        [
                            *self.ctl,
                            "show",
                            "-p",
                            "ActiveState,Result,MainPID,NRestarts",
                            self.unit,
                        ],
                        text=True,
                        timeout=4,
                    ).splitlines()
                )
                if props["MainPID"] not in ("0", str(old)):
                    msg = "UNVERIFIED_PROXY_STARTED"
                    raise ValueError(msg)
                if (
                    props["ActiveState"] == "failed"
                    and props["Result"] in ("start-limit-hit", "exit-code")
                    and props["MainPID"] == "0"
                    and props["NRestarts"] == "2"
                ):
                    return
                time.sleep(0.15)
                continue
            new = self.main_pid()
            if new > 1 and new != old:
                count = subprocess.check_output(
                    [*self.ctl, "show", "-p", "NRestarts", "--value", self.unit],
                    timeout=4,
                ).strip()
                if count != b"1":
                    msg = "UNEXPECTED_RESTART_COUNT"
                    raise ValueError(msg)
                self.pid = new
                return
            time.sleep(0.15)
        msg = "AUTOMATIC_RESTART_MISSING"
        raise ValueError(msg)

    def main_pid(self) -> int:
        """Read the unit's current MainPID through the user manager."""
        return int(
            subprocess.check_output(
                [*self.ctl, "show", "-p", "MainPID", "--value", self.unit], timeout=4
            ).strip()
        )

    def poll(self) -> "int | None":
        """Report the exited marker while the main pid has drifted."""
        return None if self.main_pid() == self.pid else 1

    def kill(self) -> None:
        """Stop the unit or reset the reviewed start-limit failure state.

        The failure probe is best-effort: a hung or timed-out is-failed must not
        skip the stop, or the unit would outlive its temporary directory.
        """
        try:
            failed = (
                subprocess.run(
                    [*self.ctl, "is-failed", "--quiet", self.unit],
                    check=False,
                    timeout=5,
                ).returncode
                == 0
            )
        except subprocess.TimeoutExpired:
            failed = False
        if self.deny and failed:
            subprocess.run([*self.ctl, "reset-failed", self.unit], check=True, timeout=5)
            return
        subprocess.run([*self.ctl, "stop", self.unit], check=True, timeout=10)

    def wait(self, timeout: "float | None" = None) -> None:
        """Systemctl stop in kill() is already synchronous."""


@contextmanager
def generation(
    root: Path,
    leaf: str,
    challenge: str,
    predecessor: "UnitProcess | subprocess.Popen[bytes] | None" = None,
    bundle: str = "readyz-client.pem",
    shadow: bool = False,
    systemd: bool = False,
    restart: bool = False,
    fault: "str | None" = None,
) -> "Iterator[tuple[UnitProcess | subprocess.Popen[bytes], dict[str, object] | None]]":
    """Publish one disposable Home attested loopback generation."""
    port = 26444 if shadow else 26443
    if not re.fullmatch("[a-f0-9]{32}", challenge):
        msg = "INVALID_CHALLENGE"
        raise ValueError(msg)
    fragment = checks(leaf)
    root = root.resolve(strict=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        msg = "PRIVATE_ROOT_REQUIRED"
        raise ValueError(msg)
    with tempfile.TemporaryDirectory(dir=root) as work:
        w = Path(work)
        sock = w / ("s-" + challenge)
        cfg = w / "cfg"
        template = (root / "template").read_text()
        lines: list[str] = []
        for line in template.splitlines():
            rendered = line
            if "bind {{" in rendered:
                rendered = f"    bind 127.0.0.1:{port}"
            if "unless { src {{" in rendered:
                rendered = "    tcp-request connection reject unless { src 127.0.0.1/32 }"
            if "    http-check send meth GET" in rendered:
                lines.append(fragment)
            lines.append(rendered)
        content = (
            "\n".join(lines)
            .replace("/etc/private-api/readyz-client.pem", str(root / bundle))
            .replace("/etc/private-api/", str(root) + "/")
            .replace(
                "maxconn 256",
                f"maxconn 16\n    nbthread 1\n    stats socket {sock} level user",
            )
            + "\n"
        )
        if (
            content.count(fragment) != 1
            or content.count("    bind ") != 1
            or f"    bind 127.0.0.1:{port}\n" not in content
        ):
            msg = "UNEXPECTED_TRIAL_TEMPLATE"
            raise ValueError(msg)
        cfg.write_text(content)
        if predecessor is not None and predecessor.poll() is not None:
            msg = "TRIAL_PREDECESSOR_EXITED"
            raise ValueError(msg)
        if systemd and (predecessor is not None or shadow or bundle != "readyz-client.pem"):
            msg = "EXPECTED_CANONICAL_UNIT_TRIAL"
            raise ValueError(msg)
        proc = (
            UnitProcess(root, cfg, challenge, restart, bool(fault))
            if systemd
            else subprocess.Popen(
                [
                    "haproxy",
                    "-db",
                    "-f",
                    cfg,
                    *(["-sf", str(predecessor.pid)] if predecessor is not None else []),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        try:

            def verify() -> None:
                """Wait for fresh attested checks and drive one readyz read."""
                end = time.monotonic() + 14
                while time.monotonic() < end:
                    if proc.poll() is not None:
                        msg = "TRIAL_PROXY_EXITED"
                        raise ValueError(msg)
                    try:
                        with socket.socket(socket.AF_UNIX) as s:
                            s.settimeout(2)
                            s.connect(str(sock))
                            pid, uid, _ = struct.unpack(
                                "3i",
                                s.getsockopt(
                                    socket.SOL_SOCKET,
                                    cast("int", getattr(socket, "SO_PEERCRED")),
                                    12,
                                ),
                            )
                            if (pid, uid) != (proc.pid, os.getuid()):
                                msg = "UNEXPECTED_SOCKET_OWNER"
                                raise ValueError(msg)
                            s.sendall(b"show stat\n")
                            s.shutdown(socket.SHUT_WR)
                            rows = [
                                r
                                for r in csv.DictReader(
                                    io.StringIO(s.makefile("r").read().removeprefix("# "))
                                )
                                if r["pxname"] == "socrat_api" and r["svname"] != "BACKEND"
                            ]
                            if (
                                shadow
                                and sorted(r["svname"] for r in rows) == sorted(SLOTS)
                                and all(
                                    r["status"] == "DOWN" and r["check_status"] == "L7RSP"
                                    for r in rows
                                )
                            ):
                                msg = "SHADOW_RESPONSE_REJECTED"
                                raise ValueError(msg)
                            if sorted(r["svname"] for r in rows) == sorted(SLOTS) and all(
                                (r["status"], r["check_status"], r["check_code"])
                                == ("UP", "L7OK", "200")
                                for r in rows
                            ):
                                break
                    except FileNotFoundError:
                        pass
                    time.sleep(0.15)
                else:
                    msg = "FRESH_ATTESTED_CHECKS_NOT_READY"
                    raise ValueError(msg)
                pem = root / "readyz-client.pem"
                host = "api.socrat.alchemmist.xyz"
                out = subprocess.check_output(
                    [
                        "curl",
                        "-q",
                        "--noproxy",
                        "*",
                        "-fsS",
                        "--max-time",
                        "4",
                        "--cacert",
                        root / "cluster-ca.pem",
                        "--cert",
                        pem,
                        "--key",
                        pem,
                        "--resolve",
                        f"{host}:{port}:127.0.0.1",
                        f"https://{host}:{port}/readyz",
                    ]
                )
                if out != b"ok" or proc.poll() is not None:
                    msg = "TRIAL_FRONTEND_NOT_READY"
                    raise ValueError(msg)

            verify()
            if restart:
                decision = json.loads((root / "recovery-selection.json").read_bytes())
                old = root / "trial-previous.pem"
                active = root / "readyz-client.pem"

                def digest(p: Path) -> str:
                    return hashlib.sha256(p.read_bytes()).hexdigest()

                if (
                    decision.get("mode") != "accepted"
                    or digest(old) != decision["rejected"]
                    or digest(active) != decision["selected"]
                ):
                    msg = "UNEXPECTED_TRIAL_SELECTION"
                    raise ValueError(msg)
                swap = w / "previous"
                os.link(old, swap)
                swap.replace(active)
                if fault:
                    selected = root / f"accepted-{decision['selected']}.pem"
                    backup = w / "saved"
                    selected.rename(backup)
                    try:
                        if fault == "wrong-bytes":
                            os.link(old, selected)
                        cast("UnitProcess", proc).crash_and_wait(deny=True)
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=2):
                                msg = "REJECTED_START_OPENED_LISTENER"
                                raise ValueError(msg)
                        except ConnectionRefusedError:
                            pass
                        if digest(active) != decision["rejected"]:
                            msg = "UNEXPECTED_CANONICAL_SWITCH"
                            raise ValueError(msg)
                        yield proc, None
                    finally:
                        backup.replace(selected)
                    return
                cast("UnitProcess", proc).crash_and_wait()
                if digest(active) != decision["selected"]:
                    msg = "RESTART_BYPASSED_SELECTION"
                    raise ValueError(msg)
                verify()
            yield (
                proc,
                {
                    "generation": f"home-loopback:{challenge}:{proc.pid}",
                    "challenge": challenge,
                    "slots": dict.fromkeys(SLOTS, leaf),
                },
            )
        finally:
            proc.kill()
            proc.wait()


def observe(
    root: Path,
    leaf: str,
    challenge: str,
    reload_trial: bool = False,
    reject_shadow: bool = False,
    crash_successor: bool = False,
) -> "dict[str, object] | None":
    """Drive one reload, shadow-rejection or crash-recovery trial over a held stream.

    The restart path simulates the documented crash boundary: known previous
    bytes stay canonical despite the newer durable decision, and linked keys
    are never edited. The predecessor is always our own disposable child after
    its first successful serving read, never a caller-provided PID. The
    draining predecessor is not a listener: the same port rebinds with the
    prior leaf, requiring fresh attestation before recovery.
    """
    if reject_shadow and crash_successor:
        msg = "ONE_FAULT_PER_TRIAL"
        raise ValueError(msg)
    if (reject_shadow or crash_successor) and not reload_trial:
        msg = "REQUIRES_PREDECESSOR"
        raise ValueError(msg)
    if not reload_trial:
        with generation(root, leaf, challenge) as (_, proof):
            return proof
    old = root / "trial-previous.pem"
    old_leaf = hashlib.sha256(
        ssl.PEM_cert_to_DER_cert(
            old.read_text().split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----"
        )
    ).hexdigest()
    if old_leaf == leaf:
        msg = "DISTINCT_LEAVES_REQUIRED"
        raise ValueError(msg)
    with generation(root, old_leaf, secrets.token_hex(16), bundle=old.name) as (
        first,
        _,
    ):
        ctx = ssl.create_default_context(cafile=root / "cluster-ca.pem")
        ctx.load_cert_chain(old)
        with (
            socket.create_connection(("127.0.0.1", 26443), timeout=4) as raw,
            ctx.wrap_socket(raw, server_hostname="api.socrat.alchemmist.xyz") as held,
        ):

            def ping(stream: ssl.SSLSocket = held) -> None:
                """One pre-upgrade request over the held pre-smoke regression client socket."""
                stream.sendall(b"GET /readyz HTTP/1.1\r\nHost: api.socrat.alchemmist.xyz\r\n\r\n")
                reply = http.client.HTTPResponse(stream)
                reply.begin()
                if reply.status != HELD_OK_STATUS or reply.read() != b"ok":
                    msg = "HELD_STREAM_FAILED"
                    raise ValueError(msg)

            ping()
            try:
                with generation(
                    root,
                    leaf,
                    secrets.token_hex(16),
                    bundle=old.name if reject_shadow else "readyz-client.pem",
                    shadow=True,
                ):
                    if reject_shadow:
                        msg = "WRONG_LEAF_UNEXPECTEDLY_ACCEPTED"
                        raise RuntimeError(msg)
            except ValueError as exc:
                if not reject_shadow or str(exc) != "SHADOW_RESPONSE_REJECTED":
                    raise
                ping()
                with (
                    socket.create_connection(("127.0.0.1", 26443), timeout=4) as fresh,
                    ctx.wrap_socket(fresh, server_hostname="api.socrat.alchemmist.xyz") as new,
                ):
                    ping(new)
                if first.poll() is not None:
                    msg = "PREDECESSOR_EXITED"
                    raise ValueError(msg) from None
                return None
            with generation(root, leaf, challenge, predecessor=first) as (
                successor,
                proof,
            ):
                ping()
                if crash_successor:
                    successor.kill()
                    successor.wait(timeout=4)
                    ping()
                    try:
                        with socket.create_connection(("127.0.0.1", 26443), timeout=2):
                            msg = "EXPECTED_NO_NEW_LISTENER"
                            raise RuntimeError(msg)
                    except ConnectionRefusedError:
                        pass
                    with generation(root, old_leaf, secrets.token_hex(16), bundle=old.name):
                        ping()
                        held.close()
                        first.wait(timeout=8)
                        return None
                held.close()
                first.wait(timeout=8)
                return proof


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("leaf")
    parser.add_argument("challenge")
    parser.add_argument("--reload-trial", action="store_true")
    parser.add_argument("--reject-shadow", action="store_true")
    parser.add_argument("--crash-successor", action="store_true")
    parser.add_argument("--systemd-start", action="store_true")
    parser.add_argument("--auto-restart", action="store_true")
    parser.add_argument("--restart-fault", choices=("missing", "wrong-bytes"))
    args = parser.parse_args()
    if args.restart_fault and not args.auto_restart:
        parser.error("requires --auto-restart")
    if args.auto_restart and not args.systemd_start:
        parser.error("requires --systemd-start")
    if args.systemd_start:
        if args.reload_trial or args.reject_shadow or args.crash_successor:
            parser.error("unit startup trial cannot be combined with fault modes")
        with generation(
            args.root,
            args.leaf,
            args.challenge,
            systemd=True,
            restart=args.auto_restart,
            fault=args.restart_fault,
        ) as (
            _,
            proof,
        ):
            pass
        raise SystemExit(0)
