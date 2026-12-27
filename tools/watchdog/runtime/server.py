#!/usr/bin/env python3
"""Watchdog service that detects VPN failures and triggers homelab failover."""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import select
import signal
import socket
import sqlite3
import ssl
import subprocess
import time
from pathlib import Path
from typing import IO, TYPE_CHECKING, Final, NoReturn, Protocol, TypedDict, cast

if TYPE_CHECKING:
    from collections.abc import Callable

CONFIG_PATH: Final = "/etc/homelab-vpn-failover/config.json"
STATE_DIR: Final = "/var/lib/homelab-vpn-failover"
NATIVE_UNITS: Final = (
    "homelab-vpn-primary.service",
    "homelab-vpn-caddy.service",
)
DEFAULT_AGENT_UNIT: Final = "k3s.service"
SYSTEMCTL_START_SINGLE_UNIT_ARG_COUNT: Final = 3
WEBSOCKET_MAX_RESPONSE_BYTES: Final = 16384
HTTP_STATUS_LINE_FIELD_COUNT: Final = 2
WITNESS_EXIT_UNAVAILABLE: Final = 255
DEFAULT_FENCED_UNITS: Final = ("k3s-agent.service", "k3s.service")


class ListenPort(TypedDict):
    """A protocol/port pair the watchdog expects to bind or observe."""

    protocol: str
    port: int | str


class WebSocketProbe(TypedDict, total=False):
    """Connection parameters for the public WebSocket health probe."""

    address: str
    port: int
    host: str
    path: str


class WatchdogConfig(TypedDict, total=False):
    """Shape of the failover config document parsed from JSON."""

    state_dir: str
    agent_unit: str
    fenced_units: list[str]
    native_units: list[str]
    timeout_seconds: int
    kubernetes_start_timeout_seconds: int
    fence_timeout_seconds: int
    boot_grace_seconds: int
    native_start_grace_seconds: int
    confirmation_checks: int
    confirmation_interval_seconds: int
    failure_threshold: int
    vpn_workload_port: int
    warm_return_enabled: bool
    coordinated_return: bool
    persistent_witness: bool
    return_api: str
    listen_ports: list[ListenPort]
    native_unit_ports: dict[str, list[ListenPort]]
    preflight_files: list[str]
    timer_policy: str
    writer_lock_device: int
    writer_lock_inode: int
    writer_interlock: bool
    databases: list[str]
    tcp_endpoints: list[tuple[str, int]]
    websocket: WebSocketProbe


class FailureCounters(TypedDict, total=False):
    """Boot-scoped failure counters persisted under the state directory."""

    boot_id: str
    failures: int
    grace_until: int


class RehearsalBackend(Protocol):
    """Lab-only cluster backend driven by the staged failback rehearsal."""

    def hold_cluster_vpn_and_ingress(self) -> None:
        """Hold the cluster VPN and ingress open."""
        ...

    def start_cluster(self) -> None:
        """Start the cluster path."""
        ...

    def verify_cluster_ready_and_native_path(self) -> None:
        """Verify cluster readiness and the native path."""
        ...

    def prepare_images_and_verify_holds(self) -> None:
        """Prepare images and confirm holds still hold."""
        ...

    def stop_native(self) -> None:
        """Stop the native units."""
        ...

    def verify_native_released(self) -> None:
        """Verify the native path released its ports."""
        ...

    def release_cluster_workloads(self) -> None:
        """Release the held cluster workloads."""
        ...

    def verify_external_cluster_tunnel(self) -> None:
        """Verify the external cluster tunnel came up."""
        ...

    def fence_cluster_and_verify_release(self) -> None:
        """Re-fence the cluster and confirm release."""
        ...

    def ensure_native_running(self) -> None:
        """Ensure the native VPN is running again."""
        ...


class Watchdog:
    """Watchdog that monitors link health and triggers VPN failover."""

    def __init__(self, config: WatchdogConfig) -> None:
        """Initialize the failover watchdog."""
        self.config: WatchdogConfig = config
        self.state = Path(config.get("state_dir", STATE_DIR))
        self.agent = config.get("agent_unit", DEFAULT_AGENT_UNIT)
        self.fenced_units = list(
            dict.fromkeys(
                [
                    *config.get("fenced_units", list(DEFAULT_FENCED_UNITS)),
                    self.agent,
                ]
            )
        )
        self.units = config.get("native_units", list(NATIVE_UNITS))
        self.timeout = config.get("timeout_seconds", 4)

    def write(self, name: str, data: object) -> None:
        """Persist state data atomically to the state directory."""
        target = self.state / name
        temporary = target.with_suffix(".tmp")
        with temporary.open("w") as stream:
            temporary.chmod(0o600)
            stream.write(json.dumps(data))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
        descriptor = os.open(self.state, os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def command(self, *args: str) -> str:
        """Run a command with the configured timeout and return its stdout.

        A rejoining etcd voter may need longer than ordinary unit operations,
        so a lone fenced-unit start gets the Kubernetes start timeout.
        """
        timeout = (
            self.config.get("kubernetes_start_timeout_seconds", 180)
            if len(args) == SYSTEMCTL_START_SINGLE_UNIT_ARG_COUNT
            and args[:2] == ("systemctl", "start")
            and args[2] in self.fenced_units
            else 40
        )
        return subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=timeout
        ).stdout.strip()

    def service_installed(self, unit: str) -> bool:
        """Report whether a systemd unit is installed on this host."""
        state = self.command("systemctl", "show", unit, "--property=LoadState", "--value")
        if state == "not-found":
            return False
        if state not in ("loaded", "masked"):
            msg = f"Cannot verify systemd unit: {unit}: {state}"
            raise RuntimeError(msg)
        return True

    def service_active(self, unit: str) -> bool:
        """Report whether a systemd unit is currently active."""
        return self.command("systemctl", "show", unit, "--property=ActiveState", "--value") not in (
            "inactive",
            "failed",
        )

    def kubernetes_group(self, group: str) -> bool:
        """Check whether a cgroup belongs to Kubernetes or a fenced unit."""
        return "kubepods" in group or any("/" + unit in group for unit in self.fenced_units)

    def processes(self) -> list[int]:
        """Enumerate Kubernetes processes with their cgroup and cmdline."""
        result = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                group = (entry / "cgroup").read_text()
                status = (entry / "stat").read_text().rsplit(")", 1)[1].split()[0]
            except FileNotFoundError:
                continue
            if status != "Z" and self.kubernetes_group(group):
                result.append(int(entry.name))
        return result

    def terminate(self, pid: int, sig: int) -> None:
        """Signal a PID and wait for it to exit via pidfd."""
        pidfd_open = cast("Callable[[int], int]", getattr(os, "pidfd_open"))
        pidfd_send_signal = cast("Callable[[int, int], None]", getattr(signal, "pidfd_send_signal"))
        try:
            descriptor = pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            try:
                group = Path("/proc", str(pid), "cgroup").read_text()
            except FileNotFoundError:
                return
            if not self.kubernetes_group(group):
                msg = "Process cgroup changed while fencing"
                raise RuntimeError(msg)
            with contextlib.suppress(ProcessLookupError):
                pidfd_send_signal(descriptor, sig)
        finally:
            os.close(descriptor)

    def fence(self) -> None:
        """Stop and mask the fenced services, then kill Kubernetes processes."""
        installed = [unit for unit in self.fenced_units if self.service_installed(unit)]
        for unit in installed:
            self.command("systemctl", "stop", unit)
        if any(self.service_active(unit) for unit in installed):
            msg = "Kubernetes service did not stop"
            raise RuntimeError(msg)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in self.processes():
                self.terminate(pid, sig)
            deadline = time.monotonic() + self.config.get("fence_timeout_seconds", 10)
            while self.processes() and time.monotonic() < deadline:
                time.sleep(0.2)
            if not self.processes():
                return
        msg = "Kubernetes processes remain; refusing native startup"
        raise RuntimeError(msg)

    def guard(self) -> None:
        """Validate state consistency before any failover action is taken."""
        if (
            not (self.state / "active").exists()
            or any(
                self.service_installed(unit) and self.service_active(unit)
                for unit in self.fenced_units
            )
            or self.processes()
        ):
            msg = "Native startup requires verified Kubernetes fencing"
            raise RuntimeError(msg)

    @staticmethod
    def _database_identities(databases: list[str]) -> set[tuple[int, int]]:
        """Stat the database and any currently present SQLite sidecars."""
        result = set()
        for db in databases:
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    metadata = Path(db + suffix).stat()
                except FileNotFoundError:
                    if not suffix:
                        raise
                    continue
                result.add((metadata.st_dev, metadata.st_ino))
        return result

    @staticmethod
    def _reject_open_handles(proc: Path, expected: set[tuple[int, int]]) -> None:
        """Refuse a writer with any open descriptor referencing the observed inodes."""
        for process in proc.iterdir():
            if not process.name.isdecimal():
                continue
            try:
                for descriptor in (process / "fd").iterdir():
                    try:
                        target = descriptor.stat()
                    except FileNotFoundError:
                        continue
                    if (target.st_dev, target.st_ino) in expected:
                        msg = "VPN database is still open; native writer refused"
                        raise RuntimeError(msg)
            except FileNotFoundError:
                if process.exists():
                    raise

    def verify_database_idle(self, proc: Path = Path("/proc")) -> None:
        """Additional native-writer veto, never a substitute for admission fencing.

        Descriptors that close during enumeration are skipped because the
        process may be exiting; the identity set is re-checked afterwards to
        catch a database swapped in while we looked.
        """
        databases = self.config.get("databases", [])
        if not databases:
            msg = "No database identity configured"
            raise RuntimeError(msg)

        expected = self._database_identities(databases)
        self._reject_open_handles(proc, expected)
        if self._database_identities(databases) != expected:
            msg = "VPN database identity changed during inspection"
            raise RuntimeError(msg)

    def writer_guard(self) -> None:
        """Systemd pre-start: retain host fencing and reject residual DB handles."""
        self.guard()
        self.verify_database_idle()

    def occupied(self) -> list[tuple[str, int]]:
        """Report which configured listen ports are already bound on this host."""
        wanted = {(item["protocol"], int(item["port"])) for item in self.config["listen_ports"]}
        found = set()
        for protocol in ("tcp", "udp"):
            for suffix in ("", "6"):
                for line in Path("/proc/net/" + protocol + suffix).read_text().splitlines()[1:]:
                    fields = line.split()
                    if protocol == "tcp" and fields[3] != "0A":
                        continue
                    port = int(fields[1].rsplit(":", 1)[1], 16)
                    if (protocol, port) in wanted:
                        found.add((protocol, port))
        return sorted(found)

    def preflight(self) -> None:
        """Verify required preflight files exist and are non-empty."""
        for name in self.config.get("preflight_files", []):
            path = Path(name)
            if not path.is_file() or path.stat().st_size == 0:
                msg = f"Required fallback file missing or empty: {name}"
                raise RuntimeError(msg)
        for name in self.config.get("databases", []):
            path = Path(name)
            if not path.is_file() or path.stat().st_size == 0:
                msg = "VPN database missing or empty"
                raise RuntimeError(msg)
            with sqlite3.connect(
                path.as_uri() + "?mode=ro", uri=True, timeout=self.timeout
            ) as database:
                if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    msg = "VPN database integrity check failed"
                    raise RuntimeError(msg)

    def health(self) -> dict[str, object]:
        """Probe configured TCP endpoints and collect per-host failures.

        Never log exception text: it may contain private paths or URLs, so
        the diagnostics record only the exception class, stage and errno.
        """

        def reject(message: str) -> NoReturn:
            raise ValueError(message)

        errors: list[str] = []
        for host, port in self.config["tcp_endpoints"]:
            try:
                with socket.create_connection((host, port), self.timeout):
                    pass
            except OSError:
                errors.append("TCP listener unavailable: " + str(port))
        ws = self.config["websocket"]
        stage = "tcp_connect"
        diagnostics: dict[str, object] = {}
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            context = ssl.create_default_context()
            with socket.create_connection(
                (ws.get("address", "127.0.0.1"), ws.get("port", 443)), self.timeout
            ) as raw:
                stage = "tls_handshake"
                with context.wrap_socket(raw, server_hostname=ws["host"]) as stream:
                    stage = "websocket_response"
                    request = (
                        f"GET {ws['path']} HTTP/1.1\r\n"
                        f"Host: {ws['host']}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n"
                        "\r\n"
                    )
                    stream.sendall(request.encode())
                    response = b""
                    deadline = time.monotonic() + self.timeout
                    while (
                        b"\r\n\r\n" not in response and len(response) < WEBSOCKET_MAX_RESPONSE_BYTES
                    ):
                        stream.settimeout(max(0.01, deadline - time.monotonic()))
                        part = stream.recv(4096)
                        if not part or time.monotonic() >= deadline:
                            break
                        response += part
                    lines = response.split(b"\r\n\r\n", 1)[0].decode("latin1").split("\r\n")
                    headers = dict(line.lower().split(":", 1) for line in lines[1:] if ":" in line)
                    expected = base64.b64encode(
                        hashlib.sha1(
                            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
                        ).digest()
                    ).decode()
                    status = (
                        lines[0].split()[1]
                        if len(lines[0].split()) >= HTTP_STATUS_LINE_FIELD_COUNT
                        else ""
                    )
                    diagnostics["http_status"] = int(status) if status.isdigit() else None
                    if (
                        len(lines[0].split()) < HTTP_STATUS_LINE_FIELD_COUNT
                        or lines[0].split()[1] != "101"
                    ):
                        reject("WebSocket upgrade rejected")
                    accept = next(
                        (
                            line.split(":", 1)[1].strip()
                            for line in lines[1:]
                            if line.lower().startswith("sec-websocket-accept:")
                        ),
                        "",
                    )
                    if accept != expected or headers.get("upgrade", "").strip() != "websocket":
                        reject("WebSocket handshake invalid")
        except (OSError, ValueError) as error:
            errors.append("Public VPN TLS/WebSocket handshake failed")
            diagnostics.update(stage=stage, exception=type(error).__name__)
            if isinstance(error, ssl.SSLCertVerificationError):
                diagnostics["tls_verify_code"] = error.verify_code
            if isinstance(error, OSError) and error.errno is not None:
                diagnostics["errno"] = error.errno
            return {
                "healthy": False,
                "errors": errors,
                "websocket_diagnostics": diagnostics,
            }
        return {"healthy": not errors, "errors": errors}

    def clock(self) -> tuple[str, float]:
        """Return the boot identifier and current uptime in seconds."""
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip(), float(
            Path("/proc/uptime").read_text().split()[0]
        )

    def counters(self, boot: str) -> FailureCounters:
        """Load accumulated failure counters if they belong to this boot."""
        try:
            saved = cast("FailureCounters", json.loads((self.state / "failures.json").read_text()))
        except (FileNotFoundError, ValueError):
            saved = cast("FailureCounters", {})
        return (
            saved
            if saved.get("boot_id") == boot
            else {
                "boot_id": boot,
                "failures": 0,
                "grace_until": self.config.get("boot_grace_seconds", 180),
            }
        )

    def stalled_first_start(self) -> bool:
        """Allow only the opted-in NL boot path to time out a never-ready server."""
        if (
            os.environ.get("HOMELAB_NL_BOOT_RECOVERY") != "socrat-2"
            or socket.gethostname() != "socrat-2"
            or self.agent != "k3s.service"
            or self.config.get("timer_policy")
            or self.config.get("writer_interlock")
            or not self.config.get("coordinated_return")
            or not self.config.get("warm_return_enabled")
        ):
            return False
        before = time.monotonic_ns() // 1000
        report = self.command(
            "systemctl",
            "show",
            self.agent,
            "--property=ActiveState,SubState,ActiveEnterTimestampMonotonic,InactiveExitTimestampMonotonic",
        )
        fields = dict(line.split("=", 1) for line in report.splitlines())
        started = fields.pop("InactiveExitTimestampMonotonic", "")
        limit_us = 300 * 1_000_000
        return (
            len(report.splitlines()) == len(fields) + 1
            and fields
            == {
                "ActiveState": "activating",
                "SubState": "start",
                "ActiveEnterTimestampMonotonic": "0",
            }
            and started.isascii()
            and started.isdecimal()
            and 0 < int(started) <= before - limit_us
            and not self.occupied()
        )

    def fencing_evidence(self, health: dict[str, object]) -> bool:
        """Require both probe failures and exclude serving or still-starting owners."""
        errors = cast("list[str]", health.get("errors", []))
        port = self.config.get("vpn_workload_port", 32087)
        if health["healthy"] or not {
            f"TCP listener unavailable: {port}",
            "Public VPN TLS/WebSocket handshake failed",
        }.issubset(errors):
            return False
        if self.service_active(self.agent) and not self.stalled_first_start():
            return False
        for pid in self.processes():
            path = Path("/proc") / str(pid)
            try:
                if "kubepods" in (path / "cgroup").read_text() and (
                    (path / "comm").read_text().strip().lower().startswith(("xray", "x-ui"))
                ):
                    return False
            except FileNotFoundError:
                continue
        return True

    def return_window(self) -> float:
        """Report the persistent monotonic cooldown; a reboot restarts it anew."""
        boot, uptime = self.clock()
        marker = (self.state / "active").stat()
        generation = [boot, marker.st_ino, marker.st_mtime_ns]
        try:
            record = json.loads((self.state / "return-window.json").read_text())
        except (FileNotFoundError, ValueError):
            record = {}
        if record.get("generation") != generation:
            record = {"generation": generation, "due": uptime + 1800}
            self.write("return-window.json", record)
        return max(0, cast("int", record["due"]) - uptime)

    def confirm_failure(self, *, fencing: bool = False) -> tuple[bool, dict[str, object]]:
        """Re-check health independently before any destructive action.

        Samples are independent, taken under the existing lock.
        """
        health: dict[str, object] = {"healthy": False, "errors": []}
        for _ in range(max(1, int(self.config.get("confirmation_checks", 2)))):
            time.sleep(max(0, self.config.get("confirmation_interval_seconds", 1)))
            health = self.health()
            if health["healthy"] or (fencing and not self.fencing_evidence(health)):
                return False, health
        return True, health

    def native_warmup(self) -> None:
        """Record bootstrap evidence that native WireGuard came up cleanly."""
        boot, uptime = self.clock()
        self.write(
            "native_warmup.json",
            {
                "boot_id": boot,
                "until": uptime + self.config.get("native_start_grace_seconds", 30),
            },
        )

    def start_native_units(self) -> None:
        """Start every non-running native unit after a port warmup marker."""
        started = False
        for unit in self.units:
            if not self.service_active(unit):
                assigned = {
                    (item["protocol"], int(item["port"]))
                    for item in self.config.get("native_unit_ports", {}).get(unit, [])
                }
                if assigned.intersection(self.occupied()):
                    msg = f"Native service ports occupied: {unit}"
                    raise RuntimeError(msg)
                if not started:
                    self.native_warmup()
                started = True
                self.command("systemctl", "start", unit)

    def restart_recovery(self, boot: str) -> dict[str, object]:
        """Stop, re-guard and restart every native unit after a confirmed failure."""
        self.write("fallback_failures.json", {"boot_id": boot, "failures": 0})
        for unit in reversed(self.units):
            self.command("systemctl", "stop", unit)
        if any(self.service_active(unit) for unit in self.units) or self.occupied():
            msg = "Native VPN did not release ports for recovery restart"
            raise RuntimeError(msg)
        self.guard()
        self.native_warmup()
        for unit in self.units:
            self.command("systemctl", "start", unit)
        return {"mode": "fallback", "restarted": True, **self.health()}

    def activate(self) -> dict[str, object]:
        """Enter fallback mode after preflight, arming the active marker."""
        self.preflight()
        if not (self.state / "active").exists():
            self.write("active", {"activated_at": time.time()})
        if self.config.get("warm_return_enabled"):
            self.owner_permit.unlink(missing_ok=True)
        self.fence()
        running = [unit for unit in self.units if self.service_active(unit)]
        if not running and self.occupied():
            msg = "VPN ports still occupied; refusing native startup"
            raise RuntimeError(msg)
        self.guard()
        self.start_native_units()
        health = self.health()
        boot, uptime = self.clock()
        try:
            warmup = json.loads((self.state / "native_warmup.json").read_text())
        except (FileNotFoundError, ValueError):
            warmup = {}
        if (
            not health["healthy"]
            and warmup.get("boot_id") == boot
            and uptime < warmup.get("until", 0)
        ):
            self.write("fallback_failures.json", {"boot_id": boot, "failures": 0})
            return {"mode": "fallback", "warming_up": True, "failures": 0, **health}
        try:
            saved = json.loads((self.state / "fallback_failures.json").read_text())
        except (FileNotFoundError, ValueError):
            saved = {}
        failures = saved.get("failures", 0) if saved.get("boot_id") == boot else 0
        failures = 0 if health["healthy"] else failures + 1
        if failures >= self.config.get("failure_threshold", 4):
            confirmed, health = self.confirm_failure()
            if not confirmed:
                self.write("fallback_failures.json", {"boot_id": boot, "failures": 0})
                return {
                    "mode": "fallback",
                    "restart_cancelled": True,
                    "failures": 0,
                    **health,
                }
            return self.restart_recovery(boot)
        self.write("fallback_failures.json", {"boot_id": boot, "failures": failures})
        return {"mode": "fallback", "failures": failures, **health}

    @property
    def owner_permit(self) -> Path:
        """Return the owner permit path that gates the cluster handoff."""
        return Path("/var/lib/homelab-vpn-owner/cluster")

    def cancel_warm_return(self) -> dict[str, object]:
        """Roll back a warm return by re-entering fallback activation."""
        self.owner_permit.unlink(missing_ok=True)
        self.write("active", {"reason": "warm return rollback"})
        self.fence()
        (self.state / "warming").unlink(missing_ok=True)
        return self.activate()

    def cluster_query(self, *args: str) -> str:
        """Query the cluster API through kubectl and return its stdout."""
        return self.command(
            "k3s",
            "kubectl",
            "--server=" + self.config["return_api"],
            "--request-timeout=4s",
            *args,
        )

    def guarded_workloads(self, *, running: bool = False) -> bool:
        """Check whether the held VPN workloads are in the expected state.

        Recreate waits for kubelet to acknowledge old deletions, and a
        terminating API object is not proof a process still exists: the
        not-running path accepts it only after the node-local runtime is
        verified fenced.
        """
        for ns, name in (("x-ui", "primary"), ("traefik-edge", "traefik")):
            pods = json.loads(
                self.cluster_query(
                    "-n",
                    ns,
                    "get",
                    "pods",
                    "--field-selector",
                    "spec.nodeName=socrat-2",
                    "-o",
                    "json",
                )
            )["items"]
            relevant = [
                pod for pod in pods if any(c["name"] == name for c in pod["spec"]["containers"])
            ]
            if running:
                if len(relevant) != 1 or relevant[0]["metadata"].get("deletionTimestamp"):
                    return False
                pod = relevant[0]
                if not any(
                    "running" in st["state"] for st in pod["status"].get("containerStatuses", [])
                ):
                    return False
                spec = pod["spec"]
            else:
                if self.service_active(self.agent) or self.processes():
                    return False
                if any(not p["metadata"].get("deletionTimestamp") for p in relevant):
                    return False
                deployment = json.loads(
                    self.cluster_query("-n", ns, "get", "deployment", ns, "-o", "json")
                )
                spec = deployment["spec"]["template"]["spec"]
                if deployment["spec"]["strategy"]["type"] != "Recreate":
                    return False
            if len(spec["containers"]) != 1 or spec["containers"][0]["name"] != name:
                return False
            c = spec["containers"][0]
            permit = "test -f /run/vpn-owner/cluster"
            target = "/app/DockerEntrypoint.sh" if ns == "x-ui" else '/entrypoint.sh "$@"'
            if ns == "x-ui" and self.config.get("writer_interlock"):
                permit += " && test -f /run/vpn-owner/writer-cluster"
                target = "/writer-gate cluster"
                for key, source, dest in (
                    ("writer-gate", "/usr/local/libexec/vpn-writer-gate", "/writer-gate"),
                    (
                        "writer-lock",
                        "/var/lib/homelab-vpn-owner/writer.lock",
                        "/run/vpn-owner/writer.lock",
                    ),
                ):
                    if not any(
                        v.get("name") == key
                        and v.get("hostPath") == {"path": source, "type": "File"}
                        for v in spec["volumes"]
                    ):
                        return False
                    if not any(
                        v == {"name": key, "mountPath": dest, "readOnly": True}
                        for v in c["volumeMounts"]
                    ):
                        return False
            if c.get("command") != [
                "/bin/sh",
                "-ec",
                f"until {permit}; do sleep 0.2; done; exec {target}",
                "--",
            ]:
                return False
            if not any(
                v.get("name") == "vpn-owner"
                and v.get("hostPath", {}).get("path") == str(self.owner_permit.parent)
                for v in spec["volumes"]
            ):
                return False
            if not any(
                v.get("name") == "vpn-owner"
                and v.get("mountPath") == "/run/vpn-owner"
                and v.get("readOnly")
                for v in c["volumeMounts"]
            ):
                return False
        return True

    def confirm_return_path(self, probe: str, *, cold_start: bool = False) -> None:
        """Probe the external VPN path until it accepts a fresh connection.

        A cold ingress may not accept the first connection, so the whole
        acceptance window is bounded, not just the interval between samples.
        Missing evidence neither condemns the serving owner nor admits a new
        one: an unavailable witness defers the decision.
        """
        until = time.monotonic() + (40 if cold_start else 8)
        while time.monotonic() < until:
            try:
                subprocess.run(
                    [probe],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=min(8, max(0.01, until - time.monotonic())),
                )
            except FileNotFoundError as error:
                self.write("external-validation.json", {"status": "unavailable", "at": time.time()})
                msg = "External VPN witness unavailable"
                raise RuntimeError(msg) from error
            except subprocess.CalledProcessError as error:
                if error.returncode == WITNESS_EXIT_UNAVAILABLE:
                    self.write(
                        "external-validation.json", {"status": "unavailable", "at": time.time()}
                    )
                    msg = "External VPN witness unavailable"
                    raise RuntimeError(msg) from error
                time.sleep(0.2)
            except subprocess.TimeoutExpired:
                time.sleep(0.2)
            else:
                return
        msg = "External VPN acceptance deadline expired"
        raise RuntimeError(msg)

    def coordinated_return(
        self,
        *,
        workload_transfer: Callable[[subprocess.Popen[bytes]], dict[str, object]] | None = None,
    ) -> dict[str, object]:
        """Defer the transfer on a witness outage or busy lock; never force it."""
        if workload_transfer is not None and not (
            self.config.get("timer_policy") == "workload-only-v1"
            and self.config.get("persistent_witness") is True
        ):
            msg = "Workload return requires a durable coordinator"
            raise RuntimeError(msg)
        if self.config.get("timer_policy") == "workload-only-v1" and workload_transfer is None:
            msg = "Legacy return forbidden by workload-only timer policy"
            raise RuntimeError(msg)
        return self._coordinated_writer(workload_transfer, activating=False)

    def coordinated_activation(
        self, transfer: Callable[[subprocess.Popen[bytes]], dict[str, object]]
    ) -> dict[str, object]:
        """Use a distinct completion contract for Kubernetes-to-native transfer."""
        if not (
            self.config.get("timer_policy") == "workload-only-v1"
            and self.config.get("persistent_witness") is True
        ):
            msg = "Workload activation requires a durable coordinator"
            raise RuntimeError(msg)
        if any(
            type(self.config.get(key)) is not int or cast("int", self.config.get(key)) <= 0
            for key in ("writer_lock_device", "writer_lock_inode")
        ) or not os.access("/usr/local/sbin/homelab-vpn-fresh-tunnels", os.X_OK):
            msg = "Native writer acceptance not commissioned"
            raise RuntimeError(msg)
        return self._coordinated_writer(transfer, activating=True)

    def coordinated_first_cycle(
        self,
        k: list[str],
        old: dict[str, object],
        lock_pin: tuple[int, int],
        permit_pin: tuple[int, int],
        journal: Path,
        check_recovery: Callable[[], object],
    ) -> dict[str, object]:
        """Hold the same persistent claim until first Pod or native recovery acceptance."""
        from writer_first_cycle import commissioned_source, first_cycle

        if (
            self.config.get("timer_policy") != "workload-only-v1"
            or self.config.get("persistent_witness") is not True
        ):
            msg = "First commissioning requires the workload coordinator"
            raise RuntimeError(msg)

        def transfer(session: subprocess.Popen[bytes]) -> dict[str, object]:
            return first_cycle(
                session, k, old, lock_pin, permit_pin, journal, commissioned_source, check_recovery
            )

        return self._coordinated_writer(transfer, activating=False, first=True)

    def _coordinated_writer(
        self,
        workload_transfer: Callable[[subprocess.Popen[bytes]], dict[str, object]] | None,
        *,
        activating: bool,
        first: bool = False,
    ) -> dict[str, object]:
        """Only the SSH session that received LOCKED can finish this transfer."""
        with subprocess.Popen(
            [
                "ssh",
                "-T",
                "-F",
                "/etc/homelab-vpn-failover/transition.ssh",
                "-oBatchMode=yes",
                "-oStrictHostKeyChecking=yes",
                "-oConnectTimeout=3",
                "-oServerAliveInterval=2",
                "-oServerAliveCountMax=1",
                "vpn-transition",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as lock:
            stdout = cast("IO[bytes]", lock.stdout)
            stdin = cast("IO[bytes]", lock.stdin)
            try:
                if not select.select([stdout], [], [], 5)[0] or stdout.readline() != b"LOCKED\n":
                    if first:
                        return {"commissioning_deferred": True}
                    if activating:
                        return {"activation_deferred": True}
                    return {"mode": "fallback", "return_deferred": True}
                if lock.poll() is not None:
                    msg = "Coordinator disconnected before transfer"
                    raise RuntimeError(msg)
                result = (
                    self.warm_return(lock) if workload_transfer is None else workload_transfer(lock)
                )
                completed = result.get("mode") == "kubernetes"
                if self.config.get("persistent_witness"):
                    if activating:
                        completed = result == {
                            "mode": "native",
                            "writer_verified": True,
                            "fresh_tunnels_verified": True,
                        } and all(
                            result.get(field) is True
                            for field in ("writer_verified", "fresh_tunnels_verified")
                        )
                        if not completed:
                            msg = "Unknown writer activation outcome; retaining coordinator claim"
                            raise RuntimeError(msg)
                        from writer_acceptance import confirm

                        confirm(
                            lock,
                            self.config["writer_lock_device"],
                            self.config["writer_lock_inode"],
                        )
                    elif first:
                        completed = result in (
                            {"mode": "kubernetes", "warm_return": True},
                            {"mode": "native", "first_migration_recovered": True},
                        )
                        if not completed or lock.poll() is not None:
                            msg = "Unknown first migration outcome; retaining coordinator claim"
                            raise RuntimeError(msg)
                    elif not (
                        (completed and result.get("warm_return") is True)
                        or (
                            result.get("mode") == "fallback"
                            and result.get("return_deferred") is True
                        )
                    ):
                        msg = "Unknown backend return outcome; retaining coordinator claim"
                        raise RuntimeError(msg)
                    stdin.write(b"COMMIT\n" if completed else b"ABORT\n")
                    stdin.flush()
                    if lock.wait(timeout=4) != 0 or stdout.read(9) != b"RELEASED\n":
                        msg = "Unconfirmed witness release; inspect ownership before retry"
                        raise RuntimeError(msg)
                return result
            finally:
                stdin.close()
                lock.terminate()

    def warm_return(self, lock: subprocess.Popen[bytes] | None = None) -> dict[str, object]:
        """Re-activate Kubernetes when the cluster path is verified healthy.

        Preflight must not remove a fence. The external probe is a provisioned,
        root-owned executable that makes a fresh authenticated VPN request.
        """
        probe = "/usr/local/sbin/homelab-vpn-external-probe"
        mem = Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]
        fs = os.statvfs("/var/lib/rancher/k3s")
        if (
            int(mem) < 512 * 1024
            or os.getloadavg()[0] > (os.cpu_count() or 1)
            or fs.f_bavail * fs.f_frsize < 2 * 1024**3
            or not self.owner_permit.parent.is_dir()
            or not self.guarded_workloads()
        ):
            return {"mode": "fallback", "return_deferred": True}
        try:
            self.confirm_return_path(probe)
        except (RuntimeError, subprocess.SubprocessError, OSError):
            return {
                "mode": "fallback",
                "return_deferred": True,
                "reason": "native-witness-precommit-failed",
            }
        self.owner_permit.unlink(missing_ok=True)
        self.write("warming", {"started": time.time()})

        def fail(message: str) -> NoReturn:
            raise RuntimeError(message)

        try:
            self.command("systemctl", "start", self.agent)
            self.cluster_query("wait", "--for=condition=Ready", "node/socrat-2", "--timeout=35s")
            deadline = time.monotonic() + 90
            while not self.guarded_workloads(running=True) and time.monotonic() < deadline:
                time.sleep(1)
            if not self.guarded_workloads(running=True) or not self.health()["healthy"]:
                fail("Warm-up did not preserve workload isolation and native path")
            self.confirm_return_path(probe)
            if lock is not None and lock.poll() is not None:
                fail("Lost independent transition lock")
            for unit in reversed(self.units):
                self.command("systemctl", "stop", unit)
            if any(self.service_active(u) for u in self.units) or self.occupied():
                fail("Native runtime did not release ownership")
            self.owner_permit.touch(exist_ok=False)
            self.confirm_return_path(probe, cold_start=True)
            if not self.health()["healthy"]:
                fail("Cluster ingress not healthy")
            (self.state / "active").unlink()
            (self.state / "warming").unlink()
        except Exception:
            self.cancel_warm_return()
            raise
        else:
            return {"mode": "kubernetes", "warm_return": True}

    def _voter_tick(self) -> dict[str, object]:
        """Never enter legacy whole-node activation through an incomplete rollout."""
        if (
            self.config.get("writer_timer_adapter") != "locked-writer-v1"
            or self.config.get("persistent_witness") is not True
        ):
            msg = "Workload-only writer timer has no commissioned adapter"
            raise RuntimeError(msg)
        from writer_timer import tick

        return tick(self)

    def tick(self) -> dict[str, object]:
        """Run one supervision cycle and return the resulting mode summary."""
        if "timer_policy" in self.config:
            if self.config["timer_policy"] != "workload-only-v1":
                msg = "Unrecognized writer timer policy"
                raise RuntimeError(msg)
            return self._voter_tick()
        if (self.state / "warming").exists():
            return self.cancel_warm_return()
        if (self.state / "inhibit").exists():
            return {"mode": "inhibited"}
        if (self.state / "active").exists():
            remaining = self.return_window()
            native = self.activate()
            if self.config.get("warm_return_enabled") and not remaining and native.get("healthy"):
                if self.config.get("coordinated_return"):
                    return self.coordinated_return()
                return self.warm_return()
            return {**native, "return_cooldown_seconds": remaining}
        boot, uptime = self.clock()
        saved = self.counters(boot)
        if uptime < saved["grace_until"]:
            return {"mode": "grace"}
        health = self.health()
        saved["failures"] = saved["failures"] + 1 if self.fencing_evidence(health) else 0
        self.write("failures.json", saved)
        if not health["healthy"]:
            self.write(
                "last_failure.json",
                {"mode": "kubernetes", "boot_id": boot, "uptime": uptime, **health},
            )
        if saved["failures"] >= self.config.get("failure_threshold", 4):
            confirmed, health = self.confirm_failure(fencing=True)
            if not confirmed:
                saved["failures"] = 0
                self.write("failures.json", saved)
                return {
                    "mode": "kubernetes",
                    "activation_cancelled": True,
                    "failures": 0,
                    **health,
                }
            return self.activate()
        return {"mode": "kubernetes", "failures": saved["failures"], **health}

    def rehearse_warm_failback(self, backend: RehearsalBackend) -> dict[str, object]:
        """Exercise the staged protocol with an injected lab backend, never from tick.

        Holding workloads must survive kubelet restarts, not just prevent
        scheduling; even a partial release/start must be undone, and a second
        writer is never started when fencing fails: the failure propagates for
        operator intervention.
        """
        backend.hold_cluster_vpn_and_ingress()
        try:
            backend.start_cluster()
            backend.verify_cluster_ready_and_native_path()
            backend.prepare_images_and_verify_holds()
            backend.stop_native()
            backend.verify_native_released()
            backend.release_cluster_workloads()
            backend.verify_external_cluster_tunnel()
        except Exception:
            backend.fence_cluster_and_verify_release()
            backend.ensure_native_running()
            raise
        return {"mode": "kubernetes"}

    def failback(self) -> dict[str, object]:
        """Exit fallback mode and restart the primary Kubernetes path.

        A failed Kubernetes start restores native service immediately rather
        than waiting for the next timer.
        """
        if not (self.state / "active").exists():
            msg = "Fallback is not active"
            raise RuntimeError(msg)
        if not self.service_installed(self.agent):
            msg = "Configured Kubernetes service is not installed; keeping native VPN"
            raise RuntimeError(msg)
        if self.agent == "k3s-agent.service" and self.service_installed("k3s.service"):
            msg = "Legacy agent target conflicts with installed server; keeping native VPN"
            raise RuntimeError(msg)
        self.fence()
        for unit in reversed(self.units):
            self.command("systemctl", "stop", unit)
        if any(self.service_active(unit) for unit in self.units) or self.occupied():
            msg = "Native VPN has not released its ports; keeping Kubernetes fenced"
            raise RuntimeError(msg)
        boot, uptime = self.clock()
        self.write(
            "failures.json",
            {
                "boot_id": boot,
                "failures": 0,
                "grace_until": uptime + self.config.get("boot_grace_seconds", 180),
            },
        )
        (self.state / "active").unlink()
        descriptor = os.open(self.state, os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            self.command("systemctl", "start", self.agent)
        except Exception:
            self.write("active", {"activated_at": time.time(), "reason": "failback failed"})
            self.fence()
            self.activate()
            raise
        return {"mode": "kubernetes", "grace": True}

    def status(self) -> dict[str, object]:
        """Return the current failover mode and inhibition summary."""
        return {
            "mode": "fallback" if (self.state / "active").exists() else "kubernetes",
            "inhibited": (self.state / "inhibit").exists(),
            **self.health(),
        }


def main() -> int | None:
    """Execute one watchdog CLI action and print its JSON result on stdout."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "tick",
            "check",
            "status",
            "guard",
            "writer_guard",
            "failback",
            "first-writer-once",
        ],
    )
    parser.add_argument("--config", default=CONFIG_PATH)
    args = parser.parse_args()
    try:
        config = cast("WatchdogConfig", json.loads(Path(args.config).read_text()))
        watchdog = Watchdog(config)
        if args.action == "first-writer-once":
            from writer_once import execute

            result = execute(watchdog)
        elif args.action in ("tick", "failback"):
            watchdog.state.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (watchdog.state / "lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                result = getattr(watchdog, args.action)()
        else:
            result = getattr(watchdog, "health" if args.action == "check" else args.action)()
        print(json.dumps(result or {"guard": True}))
        return 1 if result and result.get("healthy") is False else 0
    except Exception as error:
        print(json.dumps({"error": str(error)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
