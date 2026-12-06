"""Lab-only injector: delay replacement startup, stop exact container, observe timer."""

import json, subprocess, pathlib, time, socket, os, sys

if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
    raise RuntimeError("disposable Lima root required")
sys.path.insert(0, "/tmp/cri-stage")
import relay as r

root = r.ROOT
k = [
    "k3s",
    "kubectl",
    "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
    "--request-timeout=8s",
]
w = k + ["-n", "traefik-moscow"]
d = "deploy/moscow-direct-owner"


def run(*args):
    return subprocess.check_output(args, text=True, timeout=100).strip()


def status():
    return json.loads((root / "state.json").read_text())


def wait(f, deadline=95):
    until = time.monotonic() + deadline
    while True:
        s = status()
        if f(s):
            return s
        if time.monotonic() > until:
            raise RuntimeError(
                "deadline: "
                + str(
                    {
                        key: s.get(key)
                        for key in (
                            "mode",
                            "failure_scope",
                            "previous_owner_exit",
                            "direct_refusals",
                            "activation_hold",
                        )
                    }
                )
            )
        time.sleep(0.15)


run("systemctl", "stop", "exit-watch.timer", "exit-watch.service")
pid = run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID")
patch = [
    {
        "op": "replace",
        "path": "/spec/template/spec/containers/0/command",
        "value": ["/bin/sh", "-ec", 'sleep 24; exec /run/vpn-direct-gate "$@"', "--"],
    }
]
run(*w, "patch", d, "--type=json", "-p", json.dumps(patch))
run(*w, "rollout", "status", d, "--timeout=90s")
cid = r.Controller()._live_direct_identity()["cid"]
run("systemctl", "start", "exit-watch.timer")
s = wait(
    lambda s: s.get("healthy") and (s.get("serving_identity") or {}).get("cid") == cid
)
assert not list(root.glob("*voter-native-accepted.json"))
coordinator_loss = sys.argv[1:] == ["--coordinator-loss"]
if coordinator_loss:
    import atexit

    assert r.Controller().config.get("fixture_udp_witness") is True
    # Only the disposable loopback coordinator. Do not edit the durable claim,
    # SSH policy, controller state, or timer to simulate an absent HOME site.
    rule = [
        "-o",
        "lo",
        "-d",
        "127.0.0.1/32",
        "-p",
        "tcp",
        "--dport",
        "23222",
        "-m",
        "comment",
        "--comment",
        "fixture-coordinator-loss",
        "-j",
        "REJECT",
        "--reject-with",
        "tcp-reset",
    ]
    release = lambda: run("iptables", "-D", "OUTPUT", *rule)
    run("iptables", "-I", "OUTPUT", "1", *rule)
    atexit.register(release)

    def tunnels():
        run(
            "ip",
            "netns",
            "exec",
            "voter-udp",
            "python3",
            "-I",
            "/tmp/moscow-wireguard-peer.py",
        )

    tunnels()
    assert (
        status()["mode"] == "kubernetes"
        and r.Controller()._live_direct_identity()["cid"] == cid
    )
t0 = time.monotonic()
run("k3s", "crictl", "stop", cid)
if sys.argv[1:] in (["--interrupt-after-condition"], ["--interrupt-lifetime"]):
    # The disposable native unit's ExecStartPre signals entry and waits for release.
    lab = pathlib.Path("/run/relay-timer-test")
    s = wait(
        lambda state: (
            state.get("mode") == "voter-starting-native" and (lab / "prestart").exists()
        )
    )
    starter = int(
        run("systemctl", "show", "exit-watch.service", "--value", "-p", "MainPID")
    )
    assert starter > 1 and starter == s["voter_start_pid"]
    assert not r.active(r.NATIVE) and r.Controller().marker.is_file()
    run("systemctl", "stop", "exit-watch.timer")
    run(
        "systemctl",
        "kill",
        "--signal=SIGKILL",
        "--kill-whom=main",
        "exit-watch.service",
    )
    wait(lambda _: not pathlib.Path(f"/proc/{starter}").exists())
    (lab / "continue").touch()
    if sys.argv[1:] == ["--interrupt-lifetime"]:
        wait(
            lambda _: (
                run("systemctl", "show", r.NATIVE, "--value", "-p", "Result")
                == "exit-code"
            )
        )
        assert not r.active(r.NATIVE) and status()["mode"] == "voter-starting-native"
        assert not os.path.lexists(r.Controller().direct_permit)
        r.Controller().released()
        run(*k, "create", "cm", "interrupted-api-write", "--from-literal=value=held")
        assert (
            run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID")
            == pid
        )
        print(
            "Native exec vetoed after starter exit; no serving ports, no grant, voter accepted write"
        )
        sys.exit(0)
    wait(lambda _: r.active(r.NATIVE))
    native = run("systemctl", "show", r.NATIVE, "--value", "-p", "MainPID")
    assert pathlib.Path(f"/proc/{native}/exe").samefile(
        "/run/cri-xray/app/bin/xray-linux-arm64"
    )
    wait(
        lambda _: any(
            f"pid={native}," in row and "91.189.82.238:443" in row
            for row in run("ss", "-Hlnpt", "sport", "=", ":443").splitlines()
        )
    )
    assert status()["mode"] == "voter-starting-native" and not os.path.lexists(
        r.Controller().direct_permit
    )
    run(*k, "create", "cm", "interrupted-api-write", "--from-literal=value=held")
    assert (
        run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid
    )
    print(
        "Unsafe commissioning boundary confirmed: native bound TCP/443 after starter exit; grant remained revoked and voter accepted write"
    )
    sys.exit(0)
s = wait(lambda s: s.get("mode") == "native")
tn = time.monotonic()
run(*k, "create", "cm", "timer-native-write", "--from-literal=value=native-active")
recover_stopped = sys.argv[1:] == ["--reconcile-stopped-claim"]
post_stop = sys.argv[1:] == ["--interrupt-stopped-claim"] or recover_stopped
if sys.argv[1:] == ["--interrupt-held-claim"] or post_stop:
    lab = pathlib.Path("/run/relay-timer-test")
    (lab / ("interrupt-stopped" if post_stop else "interrupt-held")).touch(
        exist_ok=False
    )
    native = s["native_pid"]
    c = r.Controller()
    marker = c.marker.read_bytes()
    claim = pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim")
    wait(lambda _: (lab / "held-ready").exists())
    assert claim.read_bytes() == b"socrat-4\n"
    st = claim.stat()
    starter = int(
        run("systemctl", "show", "exit-watch.service", "--value", "-p", "MainPID")
    )
    assert starter > 1
    children = (
        pathlib.Path(f"/proc/{starter}/task/{starter}/children").read_text().split()
    )
    [session] = [
        int(p)
        for p in children
        if pathlib.Path(f"/proc/{p}/exe").samefile("/usr/bin/ssh")
    ]
    os.kill(session, 9)
    wait(
        lambda _: (
            pathlib.Path(f"/proc/{session}/stat")
            .read_text()
            .split(") ")[1]
            .startswith("Z ")
        )
    )
    (lab / "held-release").touch()
    wait(lambda state: state.get("mode") == "voter-return-needs-inspection")
    # A new SSH session must not acquire or clear the orphaned hold.
    refused = subprocess.run(
        [
            "ssh",
            "-T",
            "-F",
            "/etc/homelab-vpn-transit/transition.ssh",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "vpn-transition",
        ],
        input=b"",
        capture_output=True,
        timeout=8,
    )
    assert (
        refused.returncode == 1
        and not refused.stdout
        and os.path.samestat(st, claim.stat())
        and claim.read_bytes() == b"socrat-4\n"
    )
    assert c.marker.read_bytes() == marker and not os.path.lexists(c.direct_permit)
    if post_stop:
        import errno

        def closed():
            assert (
                status()["mode"] == "voter-return-needs-inspection"
                and status()["interrupted_phase"] == "voter-stopping-native"
                and status()["healthy"] is False
            )
            assert (
                not r.active(r.NATIVE) and not pathlib.Path(f"/proc/{native}").exists()
            )
            assert not os.path.lexists(c.permit) and not os.path.lexists(
                c.direct_permit
            )
            c.released()
            with socket.socket() as sock:
                sock.settimeout(2)
                assert sock.connect_ex(("91.189.82.238", 443)) == errno.ECONNREFUSED

        closed()

        # Observe a subsequent timer invocation without granting or repairing anything.
        def invocation():
            return run(
                "systemctl",
                "show",
                "exit-watch.service",
                "--value",
                "-p",
                "ExecMainStartTimestampMonotonic",
            )

        previous = invocation()
        wait(lambda _: int(invocation()) > int(previous))
        closed()
        assert (
            os.path.samestat(st, claim.stat()) and claim.read_bytes() == b"socrat-4\n"
        )
        run(
            *k,
            "create",
            "cm",
            "interrupted-return-api-write",
            "--from-literal=value=held",
        )
    else:
        assert run("systemctl", "show", r.NATIVE, "--value", "-p", "MainPID") == native
        run(
            "ip",
            "netns",
            "exec",
            "voter-udp",
            "python3",
            "-I",
            "/tmp/moscow-wireguard-peer.py",
        )
    assert not list(root.glob("*voter-direct-return-accepted.json"))
    assert (
        run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid
    )
    print(
        "Lost claim after native stop: ports released, TCP refused, grants closed across another tick, durable claim retained and API writable"
        if post_stop
        else "Lost acknowledged SSH claim after waiter proof: same native owner serving both tunnels; durable claim unchanged, second session denied, inspection required"
    )
    if recover_stopped:
        import fcntl
        import hashlib
        import hmac
        import secrets
        from voter_admission import exclusive

        # Operator-only exercise, a single installed participant in this VM.
        # Never a production timer action or a way to take over an SSH session.
        run("systemctl", "stop", "exit-watch.timer", "exit-watch.service")
        c = r.Controller()
        old = c.state["serving_identity"]["sid"]
        pin = c.config["direct_voter_gate"]

        def barrier():
            return exclusive(
                c.permit.with_name("admission.lock"), (pin["device"], pin["inode"])
            )

        def prove_closed():
            closed()
            assert (
                marker == c.marker.read_bytes()
                and json.loads(marker)["generation"] == c.state["voter_generation"]
                and c.state["voter_boot"] == r.boot_id()
            )
            c.cni_gate("released")
            return c._held_replacement(old)

        with (root / "lock").open("a") as local:
            fcntl.flock(local, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with barrier(), (claim.parent / "transition.lock").open("r") as mutex:
                fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
                expected = prove_closed()
                assert (
                    os.path.samestat(st, claim.lstat())
                    and claim.read_bytes() == b"socrat-4\n"
                    and st.st_nlink == 1
                )
                archived = claim.with_name(f"interrupted-{st.st_ino}.claim")
                assert not os.path.lexists(archived)
                claim.rename(archived)
                fd = os.open(claim.parent, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

            def handoff(session):
                def locked():
                    if session.poll() is not None:
                        raise RuntimeError("fresh session lost")

                with barrier():
                    assert (
                        prove_closed() == expected
                        and claim.stat().st_ino != st.st_ino
                        and claim.read_bytes() == b"socrat-4\n"
                    )
                    locked()
                    c.save(mode="fixture-reconciling-direct", healthy=False)
                    r.atomic(
                        c.direct_permit,
                        {"owner": "traefik-direct", "boot": r.boot_id()},
                    )
                try:
                    deadline = time.monotonic() + 30
                    while True:
                        locked()
                        try:
                            actual = c._live_direct_identity()
                            break
                        except RuntimeError:
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.2)
                    assert (
                        actual == expected
                        and c._sandbox_owner() == old
                        and not r.active(r.NATIVE)
                    )
                    nonce = secrets.token_bytes(32)
                    with (
                        socket.create_connection(("91.189.82.238", 32083), 3) as sock,
                        sock.makefile("rb") as stream,
                    ):
                        sock.sendall(nonce)
                        assert hmac.compare_digest(
                            stream.read(32),
                            hmac.digest((lab / "secret").read_bytes(), nonce, "sha256"),
                        )
                    run(
                        "ip",
                        "netns",
                        "exec",
                        "voter-udp",
                        "python3",
                        "-I",
                        "/tmp/moscow-wireguard-peer.py",
                    )
                    assert (
                        c._live_direct_identity() == expected
                        and not r.active(r.NATIVE)
                        and c.marker.read_bytes() == marker
                    )
                    locked()
                    c.marker.unlink()
                    c.save(
                        mode="kubernetes", healthy=True, failures=0, direct_refusals=0
                    )
                except Exception:
                    c.revoke_direct()
                    c.save(mode="fixture-reconcile-needs-inspection", healthy=False)
                    raise

            c._coordinated_return(handoff)
            assert (
                c.state["mode"] == "kubernetes"
                and not os.path.lexists(claim)
                and archived.stat().st_ino == st.st_ino
                and archived.read_bytes() == b"socrat-4\n"
            )
            c.receipt(
                "fixture-operator-direct-reconciled",
                archived_inode=st.st_ino,
                replacement=expected,
            )
        run("systemctl", "start", "exit-watch.timer")
        assert (
            run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID")
            == pid
        )
        print(
            "Operator recovery: exact orphan archived, distinct SSH claim committed and released after same-container lock/socket and fresh TCP/WG/AWG proofs"
        )
    sys.exit(0)
if coordinator_loss:
    native = s["native_pid"]
    c = r.Controller()
    marker = c.marker.read_bytes()
    claim = pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim")

    def deferred():
        return {
            p.name
            for p in root.glob("*-return-deferred.json")
            if json.loads(p.read_bytes()).get("reason") == "witness-lock-not-granted"
        }

    seen = deferred()
    for _ in range(2):
        wait(lambda state: state.get("mode") == "native" and bool(deferred() - seen))
        seen = deferred()
        tunnels()
        assert (
            run("systemctl", "show", r.NATIVE, "-p", "MainPID", "--value") == native
            and c.marker.read_bytes() == marker
            and not os.path.lexists(c.direct_permit)
            and not os.path.lexists(claim)
        )
    release()
    atexit.unregister(release)
    print(
        "Coordinator unreachable: direct survived; two automatic return deferrals kept native serving fresh WG/AWG with closed grant and no claim",
        flush=True,
    )
if sys.argv[1:] == ["--restart-voter"]:
    # Separate restart experiment: pause only the lab return scheduler. Leave
    # the native owner, grants, workload, coordinator and return deadline alone.
    run("systemctl", "stop", "exit-watch.timer", "exit-watch.service")
    from direct_sockets import parent_owns_barrier

    c = r.Controller()
    pin = c.config["direct_voter_gate"]
    native = status()["native_pid"]
    marker = c.marker.read_bytes()
    assert c.config.get("fixture_udp_witness") is True
    assert (
        run("systemctl", "show", "relay-voter-lab", "-p", "KillMode", "--value")
        == "process"
    )

    def verify_native():
        assert (
            status()["mode"] == "native"
            and c.marker.read_bytes() == marker
            and not os.path.lexists(c.direct_permit)
        )
        assert run("systemctl", "show", r.NATIVE, "-p", "MainPID", "--value") == native
        assert pathlib.Path(f"/proc/{native}/exe").samefile(
            "/run/cri-xray/app/bin/xray-linux-arm64"
        )
        assert parent_owns_barrier(
            pathlib.Path("/proc/locks").read_text().splitlines(),
            int(native),
            pin["owner_device"],
            pin["owner_inode"],
        )
        for proto, ports in [("t", r.TCP), ("u", r.UDP)]:
            for port in ports:
                rows = run(
                    "ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)
                ).splitlines()
                assert (
                    len(rows) == 1
                    and f"pid={native}," in rows[0]
                    and f"91.189.82.238:{port}" in rows[0]
                )
        run(
            "ip",
            "netns",
            "exec",
            "voter-udp",
            "python3",
            "-I",
            "/tmp/moscow-wireguard-peer.py",
        )

    uid = run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.metadata.uid}")
    verify_native()
    run("systemctl", "stop", "relay-voter-lab")
    assert not pathlib.Path(f"/proc/{pid}").exists()
    verify_native()
    run("systemctl", "start", "relay-voter-lab")
    newpid = run("systemctl", "show", "relay-voter-lab", "-p", "MainPID", "--value")
    assert int(newpid) > 1 and newpid != pid
    wait(
        lambda _: (
            subprocess.run(
                k + ["get", "--raw=/readyz"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
    )
    verify_native()
    assert (
        run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.metadata.uid}")
        == uid
    )
    run(
        *k,
        "create",
        "cm",
        "voter-restarted-under-native",
        "--from-literal=value=verified",
    )
    print(
        "Xray PID, full public sockets and lifetime flock stable; new WG and AWG peers passed before, during and after voter stop; API write accepted",
        flush=True,
    )
    pid = newpid
    run("systemctl", "start", "exit-watch.timer")
s = wait(
    lambda s: (
        s.get("mode") == "kubernetes"
        and list(root.glob("*voter-direct-return-accepted.json"))
    )
)
tf = time.monotonic()
assert (
    not r.Controller().marker.exists()
    and not pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim").exists()
)
assert (
    run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid
    and run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.data.value}")
    == "native-active"
)
new = r.Controller()._live_direct_identity()
assert new["cid"] != cid and new["sid"] == s["serving_identity"]["sid"]
print(
    f"observed round trip: native +{tn - t0:.1f}s, direct +{tf - t0:.1f}s; API write, new container same sandbox, expected voter PID verified, no claim or marker"
)
