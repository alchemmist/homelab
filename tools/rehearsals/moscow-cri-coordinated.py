"""Exercise watchdog CRI withdrawal and real SSH coordinator on an isolated Lima voter.

Fixture preparation: chart-rendered direct-owner Deployment with synthetic route,
barrier gate, dedicated loopback sshd, local embedded voter and native Xray unit.
Never dispatch a production tick, stop a node service or load a real subscription.
"""

import fcntl
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path


def main():
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        raise RuntimeError("disposable Linux VM required")
    sys.path.insert(0, "/tmp/cri-stage")
    import relay as r
    from voter_admission import exclusive

    k = [
        "k3s",
        "kubectl",
        "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
        "--request-timeout=8s",
    ]
    nodes = json.loads(r.run(k + ["get", "nodes", "-o", "json"]).stdout)["items"]
    assert [n["metadata"]["name"] for n in nodes] == [socket.gethostname()]
    c = r.Controller()
    old = c._sandbox_owner()
    assert c.state["mode"] == "kubernetes" and not c.marker.exists()
    unit = "relay-voter-lab"
    pid = r.run(["systemctl", "show", unit, "-p", "MainPID", "--value"]).stdout.strip()
    assert int(pid) > 1
    barrier = c.permit.with_name("admission.lock")
    st = barrier.stat()
    identity = st.st_dev, st.st_ino
    key = secrets.token_bytes(32)
    addr = "91.189.82.238"
    with socket.socket() as backend:
        backend.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        backend.bind((addr, 31943))
        backend.listen()

        def serve():
            while True:
                try:
                    conn, _ = backend.accept()
                except OSError:
                    return
                with conn:
                    with conn.makefile("rb") as stream:
                        nonce = stream.read(32)
                    if len(nonce) == 32:
                        conn.sendall(hmac.digest(key, nonce, "sha256"))

        threading.Thread(target=serve, daemon=True).start()

        def probe():
            nonce = secrets.token_bytes(32)
            with socket.create_connection((addr, 32083), 3) as sock:
                sock.sendall(nonce)
                with sock.makefile("rb") as stream:
                    assert hmac.compare_digest(
                        stream.read(32), hmac.digest(key, nonce, "sha256")
                    )

        probe()
        with (r.ROOT / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with exclusive(barrier, identity):
                r.atomic(c.marker, {"at": time.time(), "fixture": True})
                c.save(mode="hostport-withdrawal")
                assert not c.permit.exists()
                same = sys.argv[1:] == ["--same-sandbox"]
                if same:
                    former = c._live_direct_identity()
                    assert former["sid"] == old
                    c.save(serving_identity=former)
                    c.revoke_direct()
                    r.run(["k3s", "crictl", "stop", former["cid"]])
                    # Wait exclusively for the held replacement, not for successful traffic.
                    deadline = time.monotonic() + 60
                    while True:
                        try:
                            waiting = c._held_replacement(old)
                            break
                        except RuntimeError:
                            if time.monotonic() > deadline:
                                raise
                            time.sleep(0.2)
                    c.released()
                else:
                    c._release_direct_workload(old)
                r.run(["systemctl", "start", r.NATIVE])
                deadline = time.monotonic() + 10
                while True:
                    if "xray" in r.run(["ss", "-Hlnpt", "sport", "=", ":32083"]).stdout:
                        break
                    if time.monotonic() > deadline:
                        raise RuntimeError("native socket not ready")
                    time.sleep(0.1)
                probe()
                c.save(mode="native")
                r.run(
                    k
                    + [
                        "create",
                        "cm",
                        "cri-native-write",
                        "--from-literal=value=native-active",
                    ]
                )

            def handoff(session):
                def claimed():
                    if (
                        session.poll() is not None
                        or Path(
                            "/var/lib/homelab-vpn-witness/transition.claim"
                        ).read_bytes()
                        != b"socrat-4\n"
                    ):
                        raise RuntimeError("coordinator lost")

                c._readmit_direct_workload(
                    old,
                    claimed,
                    lambda: exclusive(barrier, identity),
                    probe,
                    same_sandbox=same,
                )

            c._coordinated_return(handoff)
            assert (
                c.state["mode"] == "kubernetes"
                and not Path("/var/lib/homelab-vpn-witness/transition.claim").exists()
            )
        if same:
            assert (
                c._live_direct_identity() == waiting
                and waiting["sid"] == old
                and waiting["cid"] != former["cid"]
            )
            print(
                "Exact same-sandbox gate process verified before and after authenticated readmission"
            )
        assert (
            r.run(
                k + ["get", "cm", "cri-native-write", "-o", "jsonpath={.data.value}"]
            ).stdout
            == "native-active"
        )
        assert (
            r.run(
                ["systemctl", "show", unit, "-p", "MainPID", "--value"]
            ).stdout.strip()
            == pid
        )
        print(
            "Verified exact old and new CRI owners, native path and live voter write; pinned SSH claim released after direct proof"
        )


if __name__ == "__main__":
    main()
