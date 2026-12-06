#!/usr/bin/env python3
"""Node-local Moscow relay watchdog.

Never manages control-plane or management relay. The worker agent is fenced
before native start; fallback marker fences its boot. No API availability-only
failover. Native mode is sticky until explicit failback.
"""

import argparse
import base64
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import pathlib
import re
import select
import signal
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TypedDict, cast

ROOT = pathlib.Path("/var/lib/homelab-vpn-transit/relay-failover")
CONFIG = pathlib.Path("/etc/homelab-vpn-transit/failover.json")
AGENT = "k3s-agent.service"
NATIVE = "homelab-vpn-transit-native.service"
TCP = (80, 443, 32053, 32083, 32084)
UDP = (443, 32085, 32086)
WEBSOCKET_STATUS = 101
WITNESS_UNAVAILABLE_EXIT = 255
MIN_FREE_DISK_BYTES = 2 * 1024**3
FAILURE_THRESHOLD = 4


def persistent_number(value: object) -> float:
    """Numeric watch state, read as untrusted persistence: 0.0 when corrupt."""
    return float(value) if isinstance(value, (int, float)) else 0.0


class PrecommitWitnessUnavailableError(RuntimeError):
    """Independent authentication failed before native withdrawal began."""


class Diagnosis(TypedDict, total=False):
    """Autonomous classification of why four data-path failures occurred."""

    recover_local: bool
    scope: str
    upstream_probe: dict[str, object]


def run(
    args: list[str], timeout: int = 25, *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run a fixed, reviewed command and optionally require success."""
    p = subprocess.run(
        args, check=False, capture_output=True, text=True, timeout=timeout
    )
    if check and p.returncode:
        raise RuntimeError("Command failed: " + str(args[:3]))
    return p


def atomic(path: pathlib.Path, value: object) -> None:
    """Persist a JSON value atomically with fsync on file and directory."""
    tmp = path.with_suffix(".tmp")
    data = json.dumps(value, sort_keys=True).encode()
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.chmod(0o600)
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    os.fsync(fd)
    os.close(fd)


def boot_id() -> str:
    """Return the current kernel boot identifier."""
    return pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def active(unit: str) -> bool:
    """Return True when the given systemd unit reports active."""
    return run(["systemctl", "is-active", "--quiet", unit], check=False).returncode == 0


def free_ports() -> bool:
    """Verify every public port can be bound fresh (no live local owner)."""
    for typ, ports in [(socket.SOCK_STREAM, TCP), (socket.SOCK_DGRAM, UDP)]:
        for port in ports:
            with socket.socket(socket.AF_INET, typ) as s:
                # Match Go TCP listeners: TIME_WAIT is not a live port owner. Never reuse UDP.
                if typ == socket.SOCK_STREAM:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("0.0.0.0", port))
                if typ == socket.SOCK_STREAM:
                    s.listen(1)
    return True


def identity(pid: int, cid: str) -> dict[str, object] | None:
    """Verify the pid belongs to the reviewed container id and return its identity."""
    p = pathlib.Path("/proc") / str(pid)
    if not p.exists():
        return None
    cg = (p / "cgroup").read_text()
    if cid not in cg:
        msg = "Container id mismatch in cgroup"
        raise RuntimeError(msg)
    if "kubepods" not in cg and "cri-containerd" not in cg:
        msg = "Process is outside the reviewed container runtime"
        raise RuntimeError(msg)
    return {"pid": pid, "cid": cid, "start": (p / "stat").read_text().split()[21]}


def pod_processes() -> list[dict[str, object]]:
    """List the vpn-transit relay pod worker identities with stable start times."""
    p = run(["k3s", "crictl", "--timeout=5s", "ps", "-o", "json"], timeout=9)
    result: list[dict[str, object]] = []
    for c in json.loads(p.stdout)["containers"]:
        labels = c.get("labels", {})
        if (
            labels.get("io.kubernetes.pod.namespace") != "vpn-transit"
            or not labels.get("io.kubernetes.pod.name", "").startswith("vpn-transit-")
            or labels.get("io.kubernetes.pod.name", "").startswith(
                "vpn-transit-rehearsal-"
            )
            or labels.get("io.kubernetes.container.name") != "relay"
        ):
            continue
        v = json.loads(
            run(["k3s", "crictl", "--timeout=5s", "inspect", c["id"]], timeout=9).stdout
        )
        i = identity(int(v["info"]["pid"]), str(c["id"]))
        if i:
            result.append(i)
    return result


def terminate_owned(i: dict[str, object]) -> None:
    """Stop the identified owned relay worker, escalating to SIGKILL if needed."""
    pid_value = i["pid"]
    if not isinstance(pid_value, int):
        reason = "Unusable container pid"
        raise TypeError(reason)
    pid = pid_value
    cid = str(i["cid"])
    now = identity(pid, cid)
    if now is None:
        return
    if now != i:
        msg = "Owned process identity changed before termination"
        raise RuntimeError(msg)
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not pathlib.Path("/proc", str(pid)).exists():
            return
        time.sleep(0.1)
    now = identity(pid, cid)
    if now == i:
        os.kill(pid, signal.SIGKILL)


def probe(
    config: dict[str, object],
    host: str = "127.0.0.1",
    source: tuple[str, int] | None = None,
    detail: dict[str, object] | None = None,
    *,
    vpn_only: bool = False,
) -> bool:
    """Probe the reviewed TLS/WebSocket data path and record stage detail."""
    # Same strict TLS/WS identity and ACLs on the local and direct upstream path.
    d = detail if detail is not None else {}
    d.update(at=time.time(), stage="connect", ok=False)
    try:
        for port in () if vpn_only else (32053, 32083, 32084):
            d.update(stage="tcp", port=port)
            with socket.create_connection(
                (host, port), timeout=2, source_address=source
            ):
                pass
        d.update(stage="tcp", port=443)
        with socket.create_connection(
            (host, 443), timeout=3, source_address=source
        ) as sock:
            d["stage"] = "tls"
            with ssl.create_default_context().wrap_socket(
                sock, server_hostname="vpn.alchemmist.xyz"
            ) as t:
                d["stage"] = "websocket"
                req = (
                    "GET "
                    + str(config["ws_path"])
                    + " HTTP/1.1\r\nHost: vpn.alchemmist.xyz\r\n"
                    + "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    + "Sec-WebSocket-Key: "
                    + base64.b64encode(os.urandom(16)).decode("ascii")
                    + "\r\nSec-WebSocket-Version: 13\r\n\r\n"
                )
                t.sendall(req.encode())
                line = t.recv(1024).split(b"\r\n")[0]
                # Record only the numeric HTTP status, never the private path/response body.
                parts = line.split()
                d["http_status"] = (
                    int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                )
                if d["http_status"] != WEBSOCKET_STATUS:
                    msg = "Websocket upgrade did not return switching protocols"
                    raise RuntimeError(msg)
        d.update(stage="complete", ok=True)
        return True
    except (OSError, RuntimeError, ssl.SSLError) as e:
        d.update(error=type(e).__name__, errno=getattr(e, "errno", None))
        raise


def local_listeners_respond() -> bool:
    """Check whether every local data-path port accepts a TCP connection."""
    for port in (32053, 32083, 32084, 443):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass
        except OSError:
            return False
    return True


class Controller:
    """Failover controller for the VPN transit links."""

    def __init__(self) -> None:
        """Load config and persisted state for the failover controller."""
        self.config: dict[str, object] = cast(
            "dict[str, object]", json.loads(CONFIG.read_text())
        )
        self.marker = ROOT / "fallback.active"
        self.state: dict[str, object] = (
            json.loads((ROOT / "state.json").read_text())
            if (ROOT / "state.json").exists()
            else {"mode": "prepared", "failures": 0}
        )

    def save(self, **fields: object) -> None:
        """Persist updated state fields atomically."""
        self.state.update(fields)
        atomic(ROOT / "state.json", self.state)

    def receipt(self, action: str, **fields: object) -> None:
        """Append a timestamped receipt file for the taken action."""
        v = {"action": action, "at": time.time(), **fields}
        atomic(ROOT / (str(time.time_ns()) + "-" + action + ".json"), v)

    def hostport_owner(self) -> bool:
        """Report whether the configured owner runs the coordinated CNI gates."""
        owner = self.config.get("cluster_public_owner", "legacy-relay")
        if owner == "legacy-relay":
            return False
        if owner not in ("traefik-hostport", "traefik-direct") or not all(
            self.config.get(k) is True
            for k in ("verify_cni_release", "persistent_witness", "warm_return_enabled")
        ):
            failure = "Invalid cluster owner or missing coordinated CNI gates"
            raise RuntimeError(failure)
        return True

    def direct_owner(self) -> bool:
        """Report whether the direct voter owns the public cluster entry."""
        return self.config.get("cluster_public_owner") == "traefik-direct"

    def cni_gate(self, mode: str) -> None:
        """Never infer CNI release from an empty socket table or a successful bind."""
        enabled = self.config.get("verify_cni_release", False)
        if type(enabled) is not bool or mode not in {"released", "claimed"}:
            failure = "Invalid CNI verification policy"
            raise RuntimeError(failure)
        if enabled:
            verifier = pathlib.Path(__file__).resolve().with_name("portmap.py")
            run([sys.executable, "-I", str(verifier), mode], timeout=35)

    def released(self) -> None:
        """Require both a fresh bind and absence of public CNI DNAT."""
        free_ports()
        self.cni_gate("released")

    def healthy(self) -> bool:
        """Probe endpoints and update the persistent last-probe results."""
        self.last_probe: dict[str, object] = {}
        try:
            if self.hostport_owner() and self.state.get("mode") == "kubernetes":
                self.hostport_status()
            else:
                probe(self.config, detail=self.last_probe)
            return True
        except (OSError, RuntimeError, ssl.SSLError):
            return False

    def hostport_status(self) -> dict[str, object]:
        """Independent read-only handoff gate, never inferred from legacy loopback health."""
        if self.config.get("verify_cni_release") is not True:
            failure = "Portmap verifier is required"
            raise RuntimeError(failure)
        if self.marker.exists() or active(NATIVE) or not active(AGENT):
            failure = "Expected the running cluster without native ownership"
            raise RuntimeError(failure)
        return self._claimed_probe()

    def _claimed_probe(self) -> dict[str, object]:
        sid = self._sandbox_owner() if self.direct_owner() else None
        if sid is None:
            self.cni_gate("claimed")
        detail: dict[str, object] = {}
        probe(self.config, host="91.189.82.238", detail=detail)
        if sid is not None:
            if self._sandbox_owner() != sid:
                failure = "Direct socket owner changed during probe"
                raise RuntimeError(failure)
            return {"verified_direct_owner": sid, "public_vpn_probe": detail}
        self.cni_gate("claimed")
        return {"verified_cluster_hostports": True, "public_vpn_probe": detail}

    def public_vpn_responds(self) -> bool:
        """Probe the serving address without consulting Kubernetes or HOME."""
        host = "91.189.82.238"
        self.last_probe = {"address": host}
        try:
            return probe(self.config, host=host, detail=self.last_probe, vpn_only=True)
        except (OSError, RuntimeError):
            return False

    def _live_direct_identity(self) -> dict[str, object]:
        verifier = pathlib.Path(__file__).resolve().with_name("direct_sockets.py")
        policy = cast("dict[str, object]", self.config.get("direct_voter_gate", {}))
        if "owner_inode" in policy or "owner_device" in policy:
            p = subprocess.run(
                [sys.executable, "-I", str(verifier), "public", "locked-live-receipt"],
                input=json.dumps(policy),
                text=True,
                capture_output=True,
                timeout=35,
                check=False,
            )
            if p.returncode:
                failure = "Live direct owner and lifetime interlock not verified"
                raise RuntimeError(failure)
            return cast("dict[str, object]", json.loads(p.stdout))
        return cast(
            "dict[str, object]",
            json.loads(
                run(
                    [sys.executable, "-I", str(verifier), "public", "live-receipt"],
                    timeout=35,
                ).stdout
            ),
        )

    def _sample_serving_identity(self) -> None:
        """Sample optional read-only retirement evidence, never traffic health."""
        now = time.monotonic()
        if self.state.get(
            "identity_sample_boot"
        ) == boot_id() and now < persistent_number(
            self.state.get("identity_sample_after")
        ):
            return
        self.save(identity_sample_boot=boot_id(), identity_sample_after=now + 60)
        try:
            record = self._live_direct_identity()
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
            self.save(serving_identity=None)
            return
        self.save(serving_identity=record)

    def _previous_owner_exit(self) -> str:
        record = self.state.get("serving_identity")
        if not isinstance(record, dict) or record.get("boot") != boot_id():
            return "no-same-boot-receipt"
        verifier = pathlib.Path(__file__).resolve().with_name("direct_sockets.py")
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(verifier), "public", "exit-receipt"],
                input=json.dumps(record),
                text=True,
                capture_output=True,
                timeout=35,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "unverified"
        return "confirmed-exited" if result.returncode == 0 else "unverified"

    def recovery_scope(self) -> Diagnosis:
        # Only after the existing four failures. An upstream outage is not evidence
        # that stopping a still-listening local worker can improve the data path.
        """Determine the scope of local recovery, if any is warranted."""
        if self.direct_owner():
            # Recheck the public listener, not loopback, after the failure window.
            if self.public_vpn_responds():
                return {"recover_local": False, "scope": "public-vpn-recovered"}
            if (
                self.last_probe.get("errno") != errno.ECONNREFUSED
                or self.last_probe.get("stage") != "tcp"
            ):
                return {"recover_local": False, "scope": "public-vpn-inconclusive"}
        detail: dict[str, object] = {}
        try:
            probe(
                self.config, host="10.250.0.2", source=("10.250.0.40", 0), detail=detail
            )
            scope = "local-path-failed-upstream-healthy"
            if self.direct_owner():
                scope = "public-vpn-refused-upstream-healthy"
            elif not active(AGENT):
                scope = "local-agent-inactive"
            elif not local_listeners_respond():
                scope = "local-listener-failed"
            return {
                "recover_local": True,
                "scope": scope,
                "upstream_probe": detail,
            }
        except (OSError, RuntimeError, ssl.SSLError):
            return {
                "recover_local": False,
                "scope": "upstream-or-path-unhealthy",
                "upstream_probe": detail,
            }

    def prerequisites(self) -> None:
        """Pin the binary hash and validate the native path before use."""
        digest = hashlib.sha256(
            pathlib.Path("/usr/local/libexec/xray-transit").read_bytes()
        ).hexdigest()
        if digest != self.config["binary_sha256"]:
            msg = "Native binary hash does not match the pinned value"
            raise RuntimeError(msg)
        if not active("homelab-vpn-management-relay.service"):
            msg = "Management relay must stay active for any transition"
            raise RuntimeError(msg)
        if active("homelab-vpn-transit.service"):  # retired combined service
            msg = "Retired combined transit service must never run"
            raise RuntimeError(msg)
        r = run(["ip", "route", "get", "10.250.0.2"]).stdout
        if "dev wg-socrat" not in r:
            msg = "Upstream route must leave via the reviewed wireguard interface"
            raise RuntimeError(msg)
        if "src 10.250.0.40" not in r:
            msg = "Upstream route must use the reviewed transit source address"
            raise RuntimeError(msg)

    def _sandbox_owner(self) -> str:
        verifier = pathlib.Path(__file__).resolve().with_name("portmap.py")
        args = [sys.executable, "-I", str(verifier), "claim-id"]
        if self.direct_owner():
            if not self.hostport_owner():
                failure = "Incomplete direct-owner policy"
                raise RuntimeError(failure)
            self.cni_gate("released")
            args = [
                sys.executable,
                "-I",
                str(verifier.with_name("direct_sockets.py")),
                "public",
                "claim-id",
            ]
        sid = run(args, timeout=35).stdout.strip()
        if not re.fullmatch("[0-9a-f]{64}", sid):
            failure = "Invalid CNI sandbox identity"
            raise RuntimeError(failure)
        return sid

    def _direct_sandbox_absent(self, original: str) -> None:
        rows = json.loads(
            run(["k3s", "crictl", "pods", "-o", "json"], timeout=10).stdout
        )["items"]
        if any(
            r["state"] == "SANDBOX_READY"
            and (
                r["id"] == original
                or (
                    r["metadata"]["namespace"] == "traefik-moscow"
                    and r["labels"].get("app.kubernetes.io/name")
                    == "moscow-direct-owner"
                )
            )
            for r in rows
        ):
            failure = "Direct sandbox remains eligible to bind"
            raise RuntimeError(failure)

    @property
    def direct_permit(self) -> pathlib.Path:
        """Return the direct permit path beside the shared permit file."""
        return self.permit.with_name("direct")

    def revoke_direct(self) -> None:
        """Revoke the direct permit and fsync its containing directory."""
        self.direct_permit.unlink(missing_ok=True)
        fd = os.open(self.direct_permit.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _withdraw_sandbox(self, original: str) -> None:
        # Never stop any workload by name, free occupied ports by killing PIDs, or
        # infer success when CRI is unavailable but the NAT rules are still present.
        if active(AGENT) or active(NATIVE):
            failure = "Expected both schedulers fenced during CNI release"
            raise RuntimeError(failure)
        if self.direct_owner():
            self.cni_gate("released")
            try:
                free_ports()
            except OSError as err:
                if err.errno != errno.EADDRINUSE:
                    raise
                if self._sandbox_owner() != original:
                    failure = "Direct owner changed while fencing"
                    raise RuntimeError(failure) from None
                run(["k3s", "crictl", "--timeout=15s", "stopp", original], timeout=20)
            self._direct_sandbox_absent(original)
            self.released()
            return
        try:
            self.cni_gate("released")
        except RuntimeError:
            if self._sandbox_owner() != original:
                failure = "CNI owner changed while fencing"
                raise RuntimeError(failure) from None
            run(["k3s", "crictl", "--timeout=15s", "stopp", original], timeout=20)
        self.released()

    def _release_direct_workload(self, sid: str) -> None:
        """Withdraw only the verified workload; never stop or start a node service."""
        if not (
            self.direct_owner()
            and self.state.get("mode") == "hostport-withdrawal"
            and self.marker.is_file()
            and not self.marker.is_symlink()
            and not os.path.lexists(self.permit)
        ):
            failure = "Expected durable withdrawal fence"
            raise RuntimeError(failure)
        self.revoke_direct()
        self.cni_gate("released")
        if active(NATIVE) or self._sandbox_owner() != sid:
            failure = "Direct owner changed before withdrawal"
            raise RuntimeError(failure)
        run(["k3s", "crictl", "--timeout=15s", "stopp", sid], timeout=20)
        self.released()
        if os.path.lexists(self.direct_permit) or os.path.lexists(self.permit):
            failure = "Admission reopened during workload withdrawal"
            raise RuntimeError(failure)

    def _activate_from_hostport(self, reason: str) -> None:
        if (
            self.state.get("mode") != "kubernetes"
            or self.marker.exists()
            or active(NATIVE)
        ):
            failure = "HostPort fallback requires an unambiguous Kubernetes owner"
            raise RuntimeError(failure)
        self.prerequisites()
        # A partial claim, vanished CRI or unrelated owner blocks disruptive recovery.
        sid = self._sandbox_owner()
        atomic(self.marker, {"reason": reason, "at": time.time()})
        self.save(
            mode="hostport-withdrawal",
            healthy=False,
            return_boot=boot_id(),
            return_after=time.monotonic() + 1800,
        )
        self.permit.unlink(missing_ok=True)
        if self.direct_owner():
            self._release_direct_workload(sid)
        run(["systemctl", "stop", AGENT], timeout=75)
        if self.direct_owner():
            if (
                active(AGENT)
                or active(NATIVE)
                or os.path.lexists(self.direct_permit)
                or os.path.lexists(self.permit)
            ):
                failure = "Direct withdrawal fence lost"
                raise RuntimeError(failure)
            self.released()  # no CRI dependency after stop
        else:
            self._withdraw_sandbox(sid)
        run(["systemctl", "start", NATIVE])
        if self.direct_owner():
            # Persist only after the verified withdrawal, worker stop and native start.
            self.save(mode="direct-native-verifying", native_boot=boot_id())
        if not active(NATIVE) or not self.healthy():
            failure = "Native relay did not pass its local path check"
            raise RuntimeError(failure)
        run(["/usr/local/sbin/homelab-vpn-external-probe"], timeout=10)
        self.save(mode="native", failures=0, healthy=True)
        self.receipt(
            (
                "native-accepted-after-direct-release"
                if self.direct_owner()
                else "native-accepted-after-cni-release"
            ),
            reason=reason,
        )

    def activate(self, reason: str) -> None:
        """Enter the xray fallback mode after all prerequisites pass."""
        if self.hostport_owner():
            self._activate_from_hostport(reason)
            return
        if self.state["mode"] == "native-primary":
            msg = "Native primary cannot be reactivated as fallback"
            raise RuntimeError(msg)
        self.prerequisites()
        processes: list[dict[str, object]] = []
        try:
            processes = pod_processes()
        except (RuntimeError, subprocess.TimeoutExpired):
            if active(AGENT):
                raise
        if self.permit.parent.is_dir():
            self.permit.unlink(missing_ok=True)
        if self.config.get("warm_return_enabled"):
            self.save(return_boot=boot_id(), return_after=time.monotonic() + 1800)
        atomic(self.marker, {"reason": reason, "at": time.time()})
        self.save(mode="transition-to-native", healthy=False)
        run(["systemctl", "stop", AGENT], timeout=75)
        if active(AGENT):
            msg = "Worker agent still active after stop"
            raise RuntimeError(msg)
        with contextlib.suppress(RuntimeError, subprocess.TimeoutExpired):
            processes += pod_processes()
        unique = {i["pid"]: i for i in processes}
        for i in unique.values():
            terminate_owned(i)
        # During interrupted warm-up the original native relay may still own
        # every public port. Do not ask it to release those ports or restart it.
        if self.config.get("warm_return_enabled") and active(NATIVE):
            self.cni_gate("released")
            if not self.healthy():
                msg = "Native relay still owns ports but its path is unhealthy"
                raise RuntimeError(msg)
            self.save(mode="native", failures=0, healthy=True)
            self.receipt("native-preserved", reason=reason)
            return
        # Unknown owner means STOP, never kill it or start a competing listener.
        for _ in range(30):
            try:
                self.released()
                break
            except OSError:
                time.sleep(0.2)
        self.released()
        run(["systemctl", "start", NATIVE])
        if not active(NATIVE):
            msg = "Native relay failed to become active"
            raise RuntimeError(msg)
        for _ in range(15):
            if self.healthy():
                break
            time.sleep(1)
        if not self.healthy():
            msg = "Native relay did not become healthy after activation"
            raise RuntimeError(msg)
        self.save(mode="native", failures=0, healthy=True)
        self.receipt(
            "native-accepted", reason=reason, owned_containers_fenced=len(unique)
        )

    def promote(self) -> None:
        """Explicitly accept a healthy fenced native relay as the permanent primary."""
        self.prerequisites()
        if not self.marker.exists():
            msg = "Promotion requires the fallback marker"
            raise RuntimeError(msg)
        if self.state["mode"] != "native":
            msg = "Promotion requires the native fallback mode"
            raise RuntimeError(msg)
        if active(AGENT):
            msg = "Promotion requires the fenced agent to stay stopped"
            raise RuntimeError(msg)
        if not active(NATIVE):
            msg = "Promotion requires an active native relay"
            raise RuntimeError(msg)
        if not self.healthy():
            msg = "Promotion requires a healthy native relay"
            raise RuntimeError(msg)
        self.save(mode="native-primary", failures=0, healthy=True)
        self.receipt("native-primary-accepted")

    def demote(self) -> None:
        """Explicit rollback preparation; never starts a worker or releases its fence."""
        self.prerequisites()
        if not self.marker.exists():
            msg = "Demotion requires the fallback marker"
            raise RuntimeError(msg)
        if self.state["mode"] != "native-primary":
            msg = "Demotion requires the native-primary mode"
            raise RuntimeError(msg)
        if active(AGENT):
            msg = "Demotion requires the fenced agent to stay stopped"
            raise RuntimeError(msg)
        if not active(NATIVE):
            msg = "Demotion requires an active native relay"
            raise RuntimeError(msg)
        if not self.healthy():
            msg = "Demotion requires a healthy native relay"
            raise RuntimeError(msg)
        self.save(mode="native", failures=0, healthy=True)
        self.receipt("native-primary-demoted")

    def failback(self) -> None:
        """Return to the native primary path after re-validation."""
        self.hostport_owner()  # Validate owner before any non-coordinated legacy path.
        self.prerequisites()
        if not self.marker.exists():
            msg = "Failback requires the fallback marker"
            raise RuntimeError(msg)
        if self.state["mode"] != "native":
            msg = "Failback requires the native fallback mode"
            raise RuntimeError(msg)
        if self.config.get("warm_return_enabled"):
            self.warm_return()
            if self.state.get("mode") != "kubernetes":
                msg = "Coordinated return deferred; native relay retained"
                raise RuntimeError(msg)
            return
        self.save(mode="transition-to-kubernetes", healthy=False)
        try:
            self.cni_gate("released")
            run(["systemctl", "stop", NATIVE])
            if active(NATIVE):
                msg = "Native relay still active after stop"
                raise RuntimeError(msg)
            self.released()
            if self.permit.parent.is_dir():
                atomic(self.permit, {"owner": "kubernetes"})
            self.marker.unlink()
            fd = os.open(ROOT, os.O_DIRECTORY)
            os.fsync(fd)
            os.close(fd)
            run(["systemctl", "reset-failed", AGENT], check=False)
            run(["systemctl", "start", AGENT], timeout=75)
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                if self.healthy() and pod_processes():
                    if active(NATIVE):
                        msg = "Native relay must not stay active after cluster accept"
                        raise RuntimeError(msg)
                    self.save(mode="kubernetes", failures=0, healthy=True)
                    self.receipt("kubernetes-accepted")
                    return
                time.sleep(3)
            msg = "Pod data-path recovery deadline exceeded"
            raise RuntimeError(msg)
        except Exception:
            self.activate("failback failed; native rollback")
            raise

    @property
    def permit(self) -> pathlib.Path:
        """Path of the cluster port-ownership permit file."""
        return pathlib.Path("/var/lib/homelab-vpn-transit/port-owner/cluster")

    def agent_allowed(self) -> bool:
        """Return True only when a fenced warm return may boot the agent."""
        if not self.marker.exists():
            return not self.hostport_owner() or self.state.get("mode") == "kubernetes"
        if self.hostport_owner():
            return (
                self.state.get("mode") == "cold-agent-boot"
                and self.state.get("cold_boot") == boot_id()
                and not self.permit.exists()
                and (
                    not self.direct_owner()
                    or (
                        self.direct_permit.is_file()
                        and not self.direct_permit.is_symlink()
                    )
                )
                and not active(NATIVE)
            )
        return (
            self.config.get("warm_return_enabled") is True
            and self.state.get("mode") == "warming"
            and self.state.get("warming_boot") == boot_id()
            and not self.permit.exists()
            and active(NATIVE)
        )

    def witness(self) -> None:
        """Run the optional external witness probe and record its verdict."""
        # Optional external validation supplements mandatory local/upstream probes.
        try:
            response = run(
                ["/usr/local/sbin/homelab-vpn-external-probe"], timeout=7, check=False
            )
        except FileNotFoundError:
            self.receipt("external-validation-unavailable")
            return
        if response.returncode == WITNESS_UNAVAILABLE_EXIT:
            self.receipt("external-validation-unavailable")
        elif response.returncode:
            msg = "Reachable external VPN client rejected path"
            raise RuntimeError(msg)

    def warm_return(self) -> None:
        """Coordinate the witnessed return to the kubernetes data path."""
        self._coordinated_return(self._handoff)

    def _coordinated_return(
        self, handoff: Callable[[subprocess.Popen[bytes]], None]
    ) -> None:
        """Use the one durable socrat-1 claim; EOF never authorizes release."""
        with subprocess.Popen(
            [
                "ssh",
                "-T",
                "-F",
                "/etc/homelab-vpn-transit/transition.ssh",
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
            stdout = lock.stdout
            stdin = lock.stdin
            if stdout is None or stdin is None:
                msg = "Witness lock pipes unavailable"
                raise RuntimeError(msg)
            try:
                token = b"LOCKED\n"
                reply = b""
                deadline = time.monotonic() + 5
                while reply != token:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([stdout], [], [], left)[0]:
                        self.receipt("return-deferred", reason="witness-lock-timeout")
                        return
                    chunk = os.read(stdout.fileno(), len(token) - len(reply))
                    reply += chunk
                    if not chunk or not token.startswith(reply):
                        self.receipt(
                            "return-deferred",
                            reason="witness-lock-not-granted",
                            ssh_status=lock.poll(),
                        )
                        return
                handoff(lock)
                mode_value = self.state["mode"]
                if self.config.get("persistent_witness"):
                    if mode_value not in ("kubernetes", "native"):
                        failure = "Unknown outcome; retaining coordinator claim"
                        raise RuntimeError(failure)
                    stdin.write(
                        b"COMMIT\n" if mode_value == "kubernetes" else b"ABORT\n"
                    )
                    stdin.flush()
                    if lock.wait(timeout=4) != 0 or stdout.read(9) != b"RELEASED\n":
                        msg = "Unconfirmed witness release; inspect ownership before retry"
                        raise RuntimeError(msg)
            finally:
                stdin.close()
                lock.terminate()

    def _held_replacement(self, old: str) -> dict[str, object]:
        previous = self.state.get("serving_identity")
        if (
            not isinstance(previous, dict)
            or previous.get("boot") != boot_id()
            or previous.get("sid") != old
        ):
            failure = "No matching same-boot serving receipt"
            raise RuntimeError(failure)
        verifier = pathlib.Path(__file__).resolve().with_name("direct_sockets.py")
        payload = {"previous": previous, "policy": self.config["direct_voter_gate"]}
        p = subprocess.run(
            [sys.executable, "-I", str(verifier), "public", "waiting-receipt"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=35,
            check=False,
        )
        if p.returncode:
            failure = "Old exit and gated replacement not verified"
            raise RuntimeError(failure)
        return cast("dict[str, object]", json.loads(p.stdout))

    def _readmit_direct_workload(
        self,
        old: str,
        locked: Callable[[], None],
        barrier: Callable[[], AbstractContextManager[None]],
        authenticate: Callable[[], None],
        *,
        same_sandbox: bool = False,
    ) -> None:
        """Live-node candidate; caller owns local transaction and remote claim.

        Not dispatched by tick. Caller must have commissioned every restart path
        and verified the fenced native owner. Never start, stop or restart K3s.
        """
        locked()
        if not (
            self.direct_owner()
            and self.hostport_owner()
            and self.state.get("mode") == "native"
            and self.marker.is_file()
            and not self.marker.is_symlink()
            and active(NATIVE)
            and re.fullmatch(r"[0-9a-f]{64}", old)
        ):
            failure = "Unverified native-to-direct precondition"
            raise RuntimeError(failure)

        def fenced() -> None:
            if os.path.lexists(self.direct_permit) or os.path.lexists(self.permit):
                failure = "Cluster admission already open"
                raise RuntimeError(failure)

        fenced()
        try:
            authenticate()
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            failure = "Native precommit witness unavailable"
            raise PrecommitWitnessUnavailableError(failure) from err
        try:
            with barrier():
                locked()
                fenced()
                self.cni_gate("released")
                waiting = self._held_replacement(old) if same_sandbox else None
                # CRI/waiter verification can outlive the SSH session.
                locked()
                self.save(mode="voter-stopping-native", healthy=False)
                run(["systemctl", "stop", NATIVE])
                if active(NATIVE):
                    failure = "Native owner still active"
                    raise RuntimeError(failure)
                self.released()
                locked()
                if same_sandbox and self._held_replacement(old) != waiting:
                    failure = "Replacement changed before readmission"
                    raise RuntimeError(failure)
                locked()
                self.save(mode="voter-direct-admitting")
                atomic(
                    self.direct_permit, {"owner": "traefik-direct", "boot": boot_id()}
                )
            deadline = time.monotonic() + 90
            sandbox = ""
            while True:
                locked()
                try:
                    sandbox = self._sandbox_owner()
                    break
                except RuntimeError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.3)
            if same_sandbox and (
                sandbox != old or self._live_direct_identity() != waiting
            ):
                failure = "Admitted process is not the verified waiting container"
                raise RuntimeError(failure)
            if (not same_sandbox and sandbox == old) or active(NATIVE):
                failure = "Expected an exclusive replacement sandbox"
                raise RuntimeError(failure)
            authenticate()
            locked()
            if self._sandbox_owner() != sandbox or active(NATIVE):
                failure = "Direct owner changed during acceptance"
                raise RuntimeError(failure)
            if same_sandbox and self._live_direct_identity() != waiting:
                failure = "Verified container changed during acceptance"
                raise RuntimeError(failure)
            locked()
            self.save(mode="voter-direct-committing")
            self.marker.unlink()
            self.save(mode="kubernetes", failures=0, healthy=True)
            self.receipt(
                "voter-direct-return-accepted", sandbox=sandbox, replacement=waiting
            )
        except Exception:
            self.revoke_direct()
            self.save(
                mode="voter-return-needs-inspection",
                healthy=False,
                interrupted_phase=self.state.get("mode"),
            )
            raise

    def _cold_handoff(self, lock: subprocess.Popen[bytes]) -> None:
        """Run exclusively under the acknowledged durable coordinator claim."""

        def locked() -> None:
            if lock.poll() is not None:
                failure = "Lost coordinator during cold return"
                raise RuntimeError(failure)

        def authenticated() -> None:
            run(["/usr/local/sbin/homelab-vpn-external-probe"], timeout=10)

        locked()
        if (
            not self.marker.exists()
            or self.state.get("mode") != "native"
            or active(AGENT)
            or not active(NATIVE)
            or self.permit.exists()
            or (self.direct_owner() and os.path.lexists(self.direct_permit))
        ):
            failure = "Expected fenced native owner"
            raise RuntimeError(failure)
        if not self.healthy():
            failure = "Native control failed before cold return"
            raise RuntimeError(failure)
        try:
            authenticated()
        except (RuntimeError, subprocess.TimeoutExpired):
            # Ownership has NOT changed. Return normally to warm_return, which
            # sends ABORT on this very session and requires RELEASED.
            locked()
            self.receipt("return-deferred", reason="native-witness-precommit-failed")
            return
        self.cni_gate("released")
        locked()
        self.save(mode="cold-stopping-native", cold_boot=boot_id(), healthy=False)
        try:
            run(["systemctl", "stop", NATIVE])
            if active(NATIVE):
                failure = "Native listener still active"
                raise RuntimeError(failure)
            self.released()
            locked()
            if self.direct_owner():
                atomic(
                    self.direct_permit, {"owner": "traefik-direct", "boot": boot_id()}
                )
            self.save(mode="cold-agent-boot", cold_boot=boot_id())
            if not self.agent_allowed():
                failure = "Agent boot gate refused cold return"
                raise RuntimeError(failure)
            run(["systemctl", "start", AGENT], timeout=90)
            deadline = time.monotonic() + 90
            claim: dict[str, object] = {}
            while True:
                locked()
                if active(NATIVE) or not active(AGENT):
                    failure = "Unexpected service ownership"
                    raise RuntimeError(failure)
                try:
                    claim = self._claimed_probe()
                    break
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(1)
            authenticated()
            locked()
            if self.direct_owner():
                if self._sandbox_owner() != claim["verified_direct_owner"]:
                    failure = "Direct owner changed during external check"
                    raise RuntimeError(failure)
            else:
                self.cni_gate("claimed")
            self.save(mode="cold-committing", cold_boot=boot_id())
            self.marker.unlink()
            fd = os.open(ROOT, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            self.save(mode="kubernetes", failures=0, healthy=True)
            self.receipt(
                "cold-direct-return-accepted"
                if self.direct_owner()
                else "cold-hostport-return-accepted"
            )
        except Exception:
            # Never restart native over uncertain DNAT or permit another unattended
            # boot. A coordinator disconnect retains the durable claim for inspection.
            if self.direct_owner():
                self.revoke_direct()
            self.save(mode="cold-return-needs-inspection", healthy=False)
            raise

    def _handoff(self, lock: subprocess.Popen[bytes]) -> None:
        """Perform the gated cluster takeover while holding the witness lock."""
        self.prerequisites()
        if (
            not self.marker.exists()
            or self.state["mode"] != "native"
            or active(AGENT)
            or not active(NATIVE)
        ):
            return
        if self.permit.exists() or not self.permit.parent.is_dir():
            return
        meminfo = pathlib.Path("/proc/meminfo").read_text().splitlines()
        available = next(
            (
                int(parts[1])
                for line in meminfo
                if (parts := line.split())
                and parts[0] == "MemAvailable:"
                and len(parts) == 3
                and parts[1].isdigit()
                and parts[2] == "kB"
            ),
            0,
        )
        disk = os.statvfs("/var/lib/rancher/k3s")
        if (
            available < 256 * 1024
            or disk.f_bavail * disk.f_frsize < MIN_FREE_DISK_BYTES
            or os.getloadavg()[0] > (os.cpu_count() or 1)
        ):
            return
        probe(self.config, host="10.250.0.2", source=("10.250.0.40", 0))
        if self.hostport_owner():
            self._cold_handoff(lock)
            return
        self.witness()
        self.save(mode="warming", warming_boot=boot_id(), failures=0)
        try:
            run(["systemctl", "start", AGENT], timeout=90)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if lock.poll() is not None:
                    msg = "Lost independent transition lock"
                    raise RuntimeError(msg)
                owners = pod_processes()
                if len(owners) == 1 and pathlib.Path(
                    f"/proc/{owners[0]['pid']}/exe"
                ).samefile("/usr/local/libexec/vpn-transit-gate"):
                    break
                time.sleep(0.5)
            else:
                msg = "No verified relay waiting at ownership gate"
                raise RuntimeError(msg)
            self.witness()
            if lock.poll() is not None:
                msg = "Lost independent transition lock"
                raise RuntimeError(msg)
            self.cni_gate("released")
            run(["systemctl", "stop", NATIVE])
            self.released()
            if lock.poll() is not None:
                msg = "Lost transition lock during native shutdown"
                raise RuntimeError(msg)
            atomic(self.permit, {"owner": "kubernetes"})
            until = time.monotonic() + 8
            while not self.healthy() and time.monotonic() < until:
                if lock.poll() is not None:
                    msg = "Lost transition lock during cluster acceptance"
                    raise RuntimeError(msg)
                time.sleep(0.2)
            self.witness()
            if (
                not self.healthy()
                or not pod_processes()
                or active(NATIVE)
                or lock.poll() is not None
            ):
                msg = "Unverified cluster handoff"
                raise RuntimeError(msg)
            self.save(mode="committing", failures=0)
            self.marker.unlink()
            self.save(mode="kubernetes", failures=0, healthy=True)
            self.receipt("warm-return-accepted")
        except Exception:
            self.activate("interrupted or failed warm return")
            raise

    def _verify_late_direct_native(self) -> None:
        """Never promote an interrupted withdrawal or infer ownership from a bind."""

        def owner() -> str:
            self.prerequisites()
            if not (
                self.direct_owner()
                and self.hostport_owner()
                and self.state.get("native_boot") == boot_id()
                and self.marker.is_file()
                and not self.marker.is_symlink()
                and not active(AGENT)
                and active(NATIVE)
                and not os.path.lexists(self.direct_permit)
                and not os.path.lexists(self.permit)
            ):
                failure = "Late native fence not verified"
                raise RuntimeError(failure)
            self.cni_gate("released")
            pid = run(
                ["systemctl", "show", NATIVE, "--value", "-p", "MainPID"]
            ).stdout.strip()
            if (
                not pid.isdigit()
                or int(pid) <= 1
                or pathlib.Path("/proc", pid, "exe").resolve()
                != pathlib.Path("/usr/local/libexec/xray-transit")
            ):
                failure = "Native executable mismatch"
                raise RuntimeError(failure)
            for proto, ports in (("t", TCP), ("u", UDP)):
                for port in ports:
                    rows = run(
                        ["ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)]
                    ).stdout.splitlines()
                    if len(rows) != 1 or re.findall(r"pid=(\d+)", rows[0]) != [pid]:
                        failure = "Native socket owner mismatch"
                        raise RuntimeError(failure)
            if not self.healthy():
                failure = "Native data path not verified"
                raise RuntimeError(failure)
            return pid

        pid = owner()
        run(["/usr/local/sbin/homelab-vpn-external-probe"], timeout=10)
        if pid != owner():
            failure = "Native owner changed during witness"
            raise RuntimeError(failure)
        self.save(mode="native", failures=0, healthy=True)
        self.receipt("direct-native-late-verified")

    def _voter_tick(self) -> None:
        """Dispatch only an explicitly commissioned, lifetime-locked relay."""
        policy = self.config.get("direct_voter_gate")
        if not (
            self.config.get("voter_adapter") == "locked-relay-v1"
            and self.direct_owner()
            and self.hostport_owner()
            and self.config.get("observe_direct_exit") is True
            and isinstance(policy, dict)
            and all(
                type(policy.get(k)) is int and policy[k] > 0
                for k in ("device", "inode", "owner_device", "owner_inode")
            )
            and (policy["device"], policy["inode"])
            != (policy["owner_device"], policy["owner_inode"])
            and isinstance(policy.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", policy["sha256"])
        ):
            raise RuntimeError("Workload-only relay timer has no commissioned adapter")
        from voter_admission import exclusive
        from voter_cycle import advance, native_owner

        witness = "/usr/local/sbin/homelab-vpn-fresh-tunnels"
        if not os.access(witness, os.X_OK):
            raise RuntimeError("Fresh independent tunnel witness not installed")

        def authenticate() -> None:
            """An unavailable witness never counts as successful authentication."""
            run([witness], timeout=15)

        advance(
            self,
            lambda: exclusive(
                self.permit.with_name("admission.lock"),
                (policy["device"], policy["inode"]),
            ),
            authenticate,
            lambda: native_owner(
                policy, "/usr/local/libexec/xray-transit", "91.189.82.238"
            ),
        )

    def tick(self) -> None:
        """Run one supervision cycle of probe, decide and act."""
        if "timer_policy" in self.config:
            if self.config["timer_policy"] != "workload-only-v1":
                raise RuntimeError("Unrecognized relay timer policy")
            self._voter_tick()
            return
        if self.config.get("warm_return_enabled") and self.state["mode"] in (
            "warming",
            "committing",
        ):
            self.activate("recover interrupted warm return")
            return
        if self.state["mode"] == "direct-native-verifying":
            self._verify_late_direct_native()
            return
        if self.state["mode"] == "prepared":
            return
        if self.marker.exists():
            ok = active(NATIVE) and self.healthy()
            # A late healthy native relay may outlive activate()'s bounded probe window.
            # Reconcile bookkeeping only: never replay activation, remove the fence or
            # start an agent. Unknown states and unhealthy transitions remain fenced.
            if self.state["mode"] == "transition-to-native" and ok:
                if active(AGENT):
                    msg = "Agent active during fenced native transition"
                    raise RuntimeError(msg)
                self.prerequisites()
                self.receipt(
                    "native-reconciled",
                    reason="native healthy after activation deadline",
                )
                self.save(mode="native", failures=0, healthy=True)
            else:
                self.save(healthy=ok, last_probe=getattr(self, "last_probe", {}))
            if (
                ok
                and self.config.get("warm_return_enabled")
                and self.state["mode"] == "native"
            ):
                boot = boot_id()
                now = time.monotonic()
                if self.state.get("return_boot") != boot:
                    self.save(return_boot=boot, return_after=now + 1800)
                elif now >= persistent_number(self.state.get("return_after")):
                    self.save(return_after=now + 1800)
                    self.warm_return()
            return
        self._supervise_cluster()

    def _supervise_cluster(self, *, preserve_worker: bool = False) -> None:
        """Classify serving-path samples, optionally without worker-level activation."""
        if self.state["mode"] != "kubernetes":
            msg = "Uncertain transition; inspect receipts, do not replay"
            raise RuntimeError(msg)
        boot = boot_id()
        if self.state.get("boot_id") != boot:
            self.save(
                boot_id=boot,
                grace_until=time.time() + 120,
                healthy=False,
                failures=0,
                direct_refusals=0,
            )
        ok = self.public_vpn_responds() if self.direct_owner() else self.healthy()
        if not ok and time.time() < persistent_number(self.state.get("grace_until", 0)):
            self.save(healthy=False, last_probe=getattr(self, "last_probe", {}))
            return
        if ok:
            self.save(grace_until=0)
        n = 0 if ok else int(persistent_number(self.state.get("failures", 0))) + 1
        # Keep health telemetry separate from consecutive evidence that can fence.
        # Do not inherit a mixed failure counter from an older controller release.
        eligible = n
        evidence: dict[str, int] = {}
        if self.direct_owner():
            detail = getattr(self, "last_probe", {})
            refused = (
                not ok
                and detail.get("address") == "91.189.82.238"
                and detail.get("stage") == "tcp"
                and detail.get("port") == 443
                and detail.get("errno") == errno.ECONNREFUSED
            )
            eligible = (
                (1 + int(persistent_number(self.state.get("direct_refusals", 0))))
                if refused
                else 0
            )
            evidence["direct_refusals"] = min(eligible, FAILURE_THRESHOLD)
        self.save(
            healthy=ok,
            failures=min(n, FAILURE_THRESHOLD),
            last_probe=getattr(self, "last_probe", {}),
            **evidence,
        )
        if ok:
            if self.direct_owner() and self.config.get("observe_direct_exit") is True:
                self._sample_serving_identity()
            if self.state.get("failure_scope") or self.state.get("activation_hold"):
                self.save(
                    failure_scope=None, activation_hold=None, previous_owner_exit=None
                )
        elif eligible >= FAILURE_THRESHOLD:
            diagnosis = self.recovery_scope()
            if self.state.get("failure_scope") != diagnosis["scope"]:
                self.receipt(
                    "failure-classified",
                    **diagnosis,
                    local_probe=getattr(self, "last_probe", {}),
                )
            self.save(failure_scope=diagnosis["scope"], failure_diagnosis=diagnosis)
            if self.direct_owner() and diagnosis["scope"] in (
                "public-vpn-recovered",
                "public-vpn-inconclusive",
            ):
                self.save(
                    direct_refusals=0, last_probe=self.last_probe, activation_hold=None
                )
            if diagnosis["recover_local"]:
                if self.direct_owner():
                    # No valid claim is a deferral, not authority to stop a worker.
                    # activate independently checks identity again before mutation.
                    try:
                        self._sandbox_owner()
                    except (OSError, RuntimeError, subprocess.TimeoutExpired) as err:
                        reason = "withdrawal-deferred-owner-unverified"
                        exit_sample = (
                            self._previous_owner_exit()
                            if self.config.get("observe_direct_exit") is True
                            else "not-sampled"
                        )
                        if (
                            self.state.get("activation_hold") != reason
                            or self.state.get("previous_owner_exit") != exit_sample
                        ):
                            self.receipt(
                                reason,
                                error=type(err).__name__,
                                local_probe=self.last_probe,
                                previous_owner_exit=exit_sample,
                            )
                        self.save(
                            activation_hold=reason, previous_owner_exit=exit_sample
                        )
                        return
                if preserve_worker:
                    self.save(
                        activation_hold="existing-owner-preserved",
                        previous_owner_exit=None,
                    )
                    return
                self.activate("four data-path failures; " + diagnosis["scope"])

    def status(self) -> dict[str, object]:
        """Return the current mode, marker and probe summary."""
        return {
            **self.state,
            "native_active": active(NATIVE),
            "agent_active": active(AGENT),
            "fallback_marker": self.marker.exists(),
            "data_path_healthy": self.healthy(),
        }


def main() -> None:
    """Dispatch the reviewed supervisor action under the exclusive tree lock."""
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument(
        "action",
        choices=[
            "tick",
            "status",
            "hostport-status",
            "activate",
            "failback",
            "promote",
            "demote",
            "agent-allowed",
        ],
    )
    a = p.parse_args()
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    # ExecCondition runs inside the controller's systemctl start operation;
    # taking the transaction lock here would deadlock the worker startup.
    if a.action == "agent-allowed":
        raise SystemExit(0 if Controller().agent_allowed() else 1)
    with (ROOT / "lock").open("a") as lock:
        try:
            fcntl.flock(
                lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if a.action == "tick" else 0)
            )
        except BlockingIOError:
            return
        c = Controller()
        if a.action == "status":
            print(json.dumps(c.status()))
        elif a.action == "hostport-status":
            print(json.dumps(c.hostport_status()))
        elif a.action == "activate":
            c.activate("explicit controlled activation")
        else:
            getattr(c, a.action)()


if __name__ == "__main__":
    main()
