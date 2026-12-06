"""Exercise watchdog CRI withdrawal and real SSH coordinator on an isolated Lima voter.

Fixture preparation: chart-rendered direct-owner Deployment with synthetic route,
barrier gate, dedicated loopback sshd, local embedded voter and native Xray unit.
Never dispatch a production tick, stop a node service or load a real subscription.
"""

import fcntl
import hmac
import operator
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import cast

if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
    failure = "disposable Linux VM required"
    raise RuntimeError(failure)
sys.path.insert(0, str(Path("/", "tmp", "cri-stage")))
import relay as r
from voter_admission import exclusive

LIVE_ID = operator.attrgetter("_live_direct_identity")
SANDBOX_OWNER = operator.attrgetter("_sandbox_owner")
HELD_REPLACEMENT = operator.attrgetter("_held_replacement")
RELEASE_WORKLOAD = operator.attrgetter("_release_direct_workload")
READMIT = operator.attrgetter("_readmit_direct_workload")
COORDINATED_RETURN = operator.attrgetter("_coordinated_return")
NONCE_LEN = 32
CLAIM_PATH = "/var/lib/homelab-vpn-witness/transition.claim"
HOSTPORT_PORT = 32083
BACKEND_PORT = 31943


def report(message: object, *, flush: bool = False) -> None:
    """Emit one rehearsal observation line to stdout."""
    sys.stdout.write(f"{message}\n")
    if flush:
        sys.stdout.flush()


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


def field_map(value: object) -> dict[str, object]:
    """Narrow a decoded JSON object for typed access."""
    return cast("dict[str, object]", value)


def row_list(value: object) -> list[dict[str, object]]:
    """Narrow a decoded JSON array for typed access."""
    return cast("list[dict[str, object]]", value)


def start_hmac_backend(key: bytes, addr: str) -> socket.socket:
    """Serve repeated HMAC proofs for the coordinator authentication channel."""
    backend = socket.socket()
    backend.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    backend.bind((addr, BACKEND_PORT))
    backend.listen()

    def serve() -> None:
        """Answer each connection with one keyed digest over the client nonce."""
        while True:
            try:
                conn, _ = backend.accept()
            except OSError:
                return
            with conn:
                with conn.makefile("rb") as stream:
                    nonce = stream.read(NONCE_LEN)
                if len(nonce) == NONCE_LEN:
                    conn.sendall(hmac.digest(key, nonce, "sha256"))

    threading.Thread(target=serve, daemon=True).start()
    return backend


def coordinator_probe(key: bytes, addr: str) -> None:
    """Prove the Xray path answers with the fixture HMAC of a fresh nonce."""
    nonce = secrets.token_bytes(NONCE_LEN)
    with socket.create_connection((addr, HOSTPORT_PORT), 3) as sock:
        sock.sendall(nonce)
        with sock.makefile("rb") as stream:
            require(
                hmac.compare_digest(
                    stream.read(NONCE_LEN), hmac.digest(key, nonce, "sha256")
                ),
                "native path must echo the keyed digest of our fresh nonce",
            )


def withdraw_controller(
    c: r.Controller, old: str, *, same: bool
) -> tuple[dict[str, object], dict[str, object]]:
    """Withdraw the direct workload, waiting for the held replacement if pinned."""
    former: dict[str, object] = {}
    waiting: dict[str, object] = {}
    c.save(mode="hostport-withdrawal")
    require(not c.permit.exists(), "permit must be gone after withdrawal")
    if same:
        former = LIVE_ID(c)()
        require(former["sid"] == old, "same-sandbox receipt must match")
        c.save(serving_identity=former)
        operator.attrgetter("revoke_direct")(c)()
        r.run(["k3s", "crictl", "stop", str(former["cid"])])
        # Wait exclusively for the held replacement, not for successful traffic.
        deadline = time.monotonic() + 60
        while True:
            try:
                waiting = HELD_REPLACEMENT(c)(old)
                break
            except RuntimeError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        c.released()
    else:
        RELEASE_WORKLOAD(c)(old)
    return former, waiting


def native_phase(k: list[str], c: r.Controller, key: bytes, addr: str) -> None:
    """Start the native unit, prove its socket, and write through the API."""
    r.run(["systemctl", "start", r.NATIVE])
    deadline = time.monotonic() + 10
    while True:
        if "xray" in r.run(["ss", "-Hlnpt", "sport", "=", ":32083"]).stdout:
            break
        if time.monotonic() > deadline:
            failure = "native socket not ready"
            raise RuntimeError(failure)
        time.sleep(0.1)
    coordinator_probe(key, addr)
    c.save(mode="native")
    r.run(
        [
            *k,
            "create",
            "cm",
            "cri-native-write",
            "--from-literal=value=native-active",
        ]
    )


def main() -> None:
    """Drive the CRI withdrawal and SSH-coordinated readmission rehearsal."""
    k = [
        "k3s",
        "kubectl",
        "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
        "--request-timeout=8s",
    ]
    nodes = row_list(
        field_map(r.run([*k, "get", "nodes", "-o", "json"]).stdout)["items"]
    )
    require(
        [str(field_map(n["metadata"])["name"]) for n in nodes]
        == [socket.gethostname()],
        "fixture cluster must contain exactly the voter node",
    )
    c = r.Controller()
    old = SANDBOX_OWNER(c)()
    require(
        c.state["mode"] == "kubernetes" and not c.marker.exists(),
        "controller should start in kubernetes mode without a fallback marker",
    )
    unit = "relay-voter-lab"
    pid = r.run(["systemctl", "show", unit, "-p", "MainPID", "--value"]).stdout.strip()
    require(int(pid) > 1, "lab relay-voter unit must run under a real pid")
    barrier = c.permit.with_name("admission.lock")
    st = barrier.stat()
    identity = st.st_dev, st.st_ino
    key = secrets.token_bytes(NONCE_LEN)
    addr = "91.189.82.238"
    same = sys.argv[1:] == ["--same-sandbox"]
    with start_hmac_backend(key, addr):
        coordinator_probe(key, addr)
        with (r.ROOT / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with exclusive(barrier, identity):

                def handoff(session: subprocess.Popen[bytes]) -> None:
                    """Hold the SSH claim while the gate proves the new owner."""

                    def claimed() -> None:
                        """Fail the handoff if the coordinator claim disappears."""
                        if (
                            session.poll() is not None
                            or Path(CLAIM_PATH).read_bytes() != b"socrat-4\n"
                        ):
                            failure = "coordinator lost"
                            raise RuntimeError(failure)

                    READMIT(c)(
                        old,
                        claimed,
                        lambda: exclusive(barrier, identity),
                        lambda: coordinator_probe(key, addr),
                        same_sandbox=same,
                    )

                r.atomic(c.marker, {"at": time.time(), "fixture": True})
                former, waiting = withdraw_controller(c, old, same=same)
                native_phase(k, c, key, addr)
                r.run(
                    [
                        *k,
                        "create",
                        "cm",
                        "cri-native-write",
                        "--from-literal=value=native-active",
                    ]
                )

                COORDINATED_RETURN(c)(handoff)
                require(
                    c.state["mode"] == "kubernetes" and not Path(CLAIM_PATH).exists(),
                    "coordinated return must end in kubernetes mode, claim released",
                )
        if same:
            require(
                LIVE_ID(c)() == waiting
                and waiting["sid"] == old
                and waiting["cid"] != former["cid"],
                "same-sandbox factory receipt must still describe the replacement",
            )
            report(
                "Exact same-sandbox gate process verified before and after "
                "authenticated readmission"
            )
        require(
            r.run(
                [*k, "get", "cm", "cri-native-write", "-o", "jsonpath={.data.value}"]
            ).stdout
            == "native-active",
            "the native-phase write must be visible through the API",
        )
        require(
            r.run(
                ["systemctl", "show", unit, "-p", "MainPID", "--value"]
            ).stdout.strip()
            == pid,
            "lab relay-voter unit must survive with the same pid",
        )
        report(
            "Verified exact old and new CRI owners, native path and live voter "
            "write; pinned SSH claim released after direct proof"
        )


if __name__ == "__main__":
    main()
