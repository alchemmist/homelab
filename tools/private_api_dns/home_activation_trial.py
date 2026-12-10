"""One disposable Home loopback activation witness; no persistent proxy changes."""

import argparse
from contextlib import contextmanager
import hashlib
import http.client
import secrets
import ssl
import csv
import io
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import time

from proxy_leaf_attestation import checks

SLOTS = ("socrat-0", "socrat-1", "socrat-5")


class UnitProcess:
    """Transient user unit, bounded even if the SSH observer disappears."""

    def __init__(self, root, cfg, challenge, restart=False, deny=False):
        self.deny = deny
        self.unit = "private-api-home-trial-" + challenge + ".service"
        self.ctl = ["systemctl", "--user"]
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
            if self.pid <= 1:
                raise ValueError("NO_UNIT_MAIN_PID")
        except BaseException:
            self.kill()
            raise

    def crash_and_wait(self, deny=False):
        old = self.pid
        if self.main_pid() != old:
            raise ValueError("UNIT_PID_DRIFT")
        subprocess.run(
            self.ctl + ["kill", "--kill-whom=main", "--signal=SIGKILL", self.unit],
            check=True,
            timeout=4,
        )
        until = time.monotonic() + 15
        while time.monotonic() < until:
            if deny:
                props = dict(
                    line.split("=", 1)
                    for line in subprocess.check_output(
                        self.ctl
                        + [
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
                    raise ValueError("UNVERIFIED_PROXY_STARTED")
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
                    self.ctl + ["show", "-p", "NRestarts", "--value", self.unit],
                    timeout=4,
                ).strip()
                if count != b"1":
                    raise ValueError("UNEXPECTED_RESTART_COUNT")
                self.pid = new
                return
            time.sleep(0.15)
        raise ValueError("AUTOMATIC_RESTART_MISSING")

    def main_pid(self):
        return int(
            subprocess.check_output(
                self.ctl + ["show", "-p", "MainPID", "--value", self.unit], timeout=4
            ).strip()
        )

    def poll(self):
        return None if self.main_pid() == self.pid else 1

    def kill(self):
        if (
            self.deny
            and subprocess.run(
                self.ctl + ["is-failed", "--quiet", self.unit]
            ).returncode
            == 0
        ):
            subprocess.run(
                self.ctl + ["reset-failed", self.unit], check=True, timeout=5
            )
            return
        subprocess.run(self.ctl + ["stop", self.unit], check=True, timeout=10)

    def wait(self):
        pass  # systemctl stop above is synchronous.


@contextmanager
def generation(
    root,
    leaf,
    challenge,
    predecessor=None,
    bundle="readyz-client.pem",
    shadow=False,
    systemd=False,
    restart=False,
    fault=None,
):
    port = 26444 if shadow else 26443
    if not re.fullmatch("[a-f0-9]{32}", challenge):
        raise ValueError("INVALID_CHALLENGE")
    fragment = checks(leaf)
    root = root.resolve(strict=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("PRIVATE_ROOT_REQUIRED")
    with tempfile.TemporaryDirectory(dir=root) as work:
        w = Path(work)
        sock = w / ("s-" + challenge)
        cfg = w / "cfg"
        template = (root / "template").read_text()
        lines = []
        for line in template.splitlines():
            if "bind {{" in line:
                line = f"    bind 127.0.0.1:{port}"
            if "unless { src {{" in line:
                line = "    tcp-request connection reject unless { src 127.0.0.1/32 }"
            if "    http-check send meth GET" in line:
                lines.append(fragment)
            lines.append(line)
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
            raise ValueError("UNEXPECTED_TRIAL_TEMPLATE")
        cfg.write_text(content)
        if predecessor is not None and predecessor.poll() is not None:
            raise ValueError("TRIAL_PREDECESSOR_EXITED")
        if systemd and (
            predecessor is not None or shadow or bundle != "readyz-client.pem"
        ):
            raise ValueError("EXPECTED_CANONICAL_UNIT_TRIAL")
        proc = (
            UnitProcess(root, cfg, challenge, restart, bool(fault))
            if systemd
            else subprocess.Popen(
                ["haproxy", "-db", "-f", cfg]
                + (["-sf", str(predecessor.pid)] if predecessor is not None else []),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        try:

            def verify():
                end = time.monotonic() + 14
                while time.monotonic() < end:
                    if proc.poll() is not None:
                        raise ValueError("TRIAL_PROXY_EXITED")
                    try:
                        with socket.socket(socket.AF_UNIX) as s:
                            s.settimeout(2)
                            s.connect(str(sock))
                            pid, uid, _ = struct.unpack(
                                "3i",
                                s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12),
                            )
                            if (pid, uid) != (proc.pid, os.getuid()):
                                raise ValueError("UNEXPECTED_SOCKET_OWNER")
                            s.sendall(b"show stat\n")
                            s.shutdown(socket.SHUT_WR)
                            rows = [
                                r
                                for r in csv.DictReader(
                                    io.StringIO(
                                        s.makefile("r").read().removeprefix("# ")
                                    )
                                )
                                if r["pxname"] == "socrat_api"
                                and r["svname"] != "BACKEND"
                            ]
                            if (
                                shadow
                                and sorted(r["svname"] for r in rows) == sorted(SLOTS)
                                and all(
                                    r["status"] == "DOWN"
                                    and r["check_status"] == "L7RSP"
                                    for r in rows
                                )
                            ):
                                raise ValueError("SHADOW_RESPONSE_REJECTED")
                            if sorted(r["svname"] for r in rows) == sorted(
                                SLOTS
                            ) and all(
                                (r["status"], r["check_status"], r["check_code"])
                                == ("UP", "L7OK", "200")
                                for r in rows
                            ):
                                break
                    except FileNotFoundError:
                        pass
                    time.sleep(0.15)
                else:
                    raise ValueError("FRESH_ATTESTED_CHECKS_NOT_READY")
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
                    raise ValueError("TRIAL_FRONTEND_NOT_READY")

            verify()
            if restart:
                # Simulate the documented crash boundary: known previous bytes still
                # canonical despite the newer durable decision. Never edit linked keys.
                decision = json.loads((root / "recovery-selection.json").read_bytes())
                old = root / "trial-previous.pem"
                active = root / "readyz-client.pem"
                digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
                if (
                    decision.get("mode") != "accepted"
                    or digest(old) != decision["rejected"]
                    or digest(active) != decision["selected"]
                ):
                    raise ValueError("UNEXPECTED_TRIAL_SELECTION")
                swap = w / "previous"
                os.link(old, swap)
                os.replace(swap, active)
                if fault:
                    selected = root / f"accepted-{decision['selected']}.pem"
                    backup = w / "saved"
                    selected.rename(backup)
                    try:
                        if fault == "wrong-bytes":
                            os.link(old, selected)
                        proc.crash_and_wait(deny=True)
                        try:
                            with socket.create_connection(
                                ("127.0.0.1", port), timeout=2
                            ):
                                raise ValueError("REJECTED_START_OPENED_LISTENER")
                        except ConnectionRefusedError:
                            pass
                        if digest(active) != decision["rejected"]:
                            raise ValueError("UNEXPECTED_CANONICAL_SWITCH")
                        yield proc, None
                    finally:
                        os.replace(backup, selected)
                    return
                proc.crash_and_wait()
                if digest(active) != decision["selected"]:
                    raise ValueError("RESTART_BYPASSED_SELECTION")
                verify()
            yield (
                proc,
                {
                    "generation": f"home-loopback:{challenge}:{proc.pid}",
                    "challenge": challenge,
                    "slots": {s: leaf for s in SLOTS},
                },
            )
        finally:
            proc.kill()
            proc.wait()


def observe(
    root,
    leaf,
    challenge,
    reload_trial=False,
    reject_shadow=False,
    crash_successor=False,
):
    if reject_shadow and crash_successor:
        raise ValueError("ONE_FAULT_PER_TRIAL")
    if (reject_shadow or crash_successor) and not reload_trial:
        raise ValueError("REQUIRES_PREDECESSOR")
    if not reload_trial:
        with generation(root, leaf, challenge) as (_, proof):
            return proof
    # The predecessor must be our own child, never a caller-provided PID.
    old = root / "trial-previous.pem"
    old_leaf = hashlib.sha256(
        ssl.PEM_cert_to_DER_cert(
            old.read_text().split("-----END CERTIFICATE-----")[0]
            + "-----END CERTIFICATE-----"
        )
    ).hexdigest()
    if old_leaf == leaf:
        raise ValueError("DISTINCT_LEAVES_REQUIRED")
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

            def ping(stream=held):
                stream.sendall(
                    b"GET /readyz HTTP/1.1\r\nHost: api.socrat.alchemmist.xyz\r\n\r\n"
                )
                reply = http.client.HTTPResponse(stream)
                reply.begin()
                if reply.status != 200 or reply.read() != b"ok":
                    raise ValueError("HELD_STREAM_FAILED")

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
                        raise RuntimeError("WRONG_LEAF_UNEXPECTEDLY_ACCEPTED")
            except ValueError as exc:
                if not reject_shadow or str(exc) != "SHADOW_RESPONSE_REJECTED":
                    raise
                ping()
                with (
                    socket.create_connection(("127.0.0.1", 26443), timeout=4) as fresh,
                    ctx.wrap_socket(
                        fresh, server_hostname="api.socrat.alchemmist.xyz"
                    ) as new,
                ):
                    ping(new)
                if first.poll() is not None:
                    raise ValueError("PREDECESSOR_EXITED")
                return None
            with generation(root, leaf, challenge, predecessor=first) as (
                successor,
                proof,
            ):
                ping()
                if crash_successor:
                    # Only this disposable child, after its first successful serving read.
                    successor.kill()
                    successor.wait(timeout=4)
                    ping()
                    try:
                        with socket.create_connection(("127.0.0.1", 26443), timeout=2):
                            raise RuntimeError("EXPECTED_NO_NEW_LISTENER")
                    except ConnectionRefusedError:
                        pass
                    # The draining predecessor is not a listener. Rebind the same port
                    # with the prior leaf, requiring fresh attestation before recovery.
                    with generation(
                        root, old_leaf, secrets.token_hex(16), bundle=old.name
                    ):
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
            print(json.dumps(proof))
        raise SystemExit(0)
    print(
        json.dumps(
            observe(
                args.root,
                args.leaf,
                args.challenge,
                args.reload_trial,
                args.reject_shadow,
                args.crash_successor,
            )
        )
    )
