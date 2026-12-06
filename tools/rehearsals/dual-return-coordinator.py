"""Disposable protocol-only exercise with actual NL/Moscow clients and forced SSH roles."""

import contextlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time


def main():
    if (
        socket.gethostname() != "lima-ingress-cni-evening"
        or os.geteuid() != 0
        or os.path.samefile("/proc/self/ns/net", "/proc/1/ns/net")
    ):
        raise RuntimeError("private Lima namespace required")
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import server, relay

    with contextlib.ExitStack() as stack:
        d = Path(
            stack.enter_context(
                tempfile.TemporaryDirectory(prefix="dual-ssh-", dir="/run")
            )
        )
        for path in (
            Path("/etc/homelab-vpn-failover"),
            Path("/etc/homelab-vpn-transit"),
            Path("/var/lib/homelab-vpn-witness"),
            relay.ROOT.parent,
        ):
            path.mkdir()
            stack.callback(shutil.rmtree, path)
        relay.ROOT.mkdir()
        relay.CONFIG.write_text(json.dumps({"persistent_witness": True}))
        c = relay.Controller()
        c.save(mode="native")
        w = server.Watchdog({"persistent_witness": True})

        def cmd(*args):
            subprocess.run(args, check=True, stdout=subprocess.DEVNULL)

        cmd("ip", "link", "set", "lo", "up")
        coord = Path(__file__).with_name("coordinator.py").resolve()
        claim = Path("/var/lib/homelab-vpn-witness/transition.claim")
        for role in ("host", "socrat-2", "socrat-4"):
            cmd("ssh-keygen", "-q", "-N", "", "-t", "ed25519", "-f", str(d / role))
        (d / "known").write_text("[127.0.0.1]:23222 " + (d / "host.pub").read_text())
        for role, base in [("socrat-2", "failover"), ("socrat-4", "transit")]:
            with (d / "authorized").open("a") as f:
                f.write(
                    f'restrict,command="/usr/bin/python3 -I {coord} {role}" '
                    + (d / (role + ".pub")).read_text()
                )
            Path(f"/etc/homelab-vpn-{base}/transition.ssh").write_text(
                f"Host vpn-transition\n HostName 127.0.0.1\n Port 23222\n User root\n IdentityFile {d / role}\n IdentitiesOnly yes\n UserKnownHostsFile {d}/known\n"
            )
        (d / "sshd").write_text(
            f"ListenAddress 127.0.0.1\nPort 23222\nHostKey {d}/host\nAuthorizedKeysFile {d}/authorized\nUsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin forced-commands-only\nDisableForwarding yes\nPidFile {d}/pid\n"
        )
        sshd = subprocess.Popen(["/usr/sbin/sshd", "-D", "-f", str(d / "sshd")])
        stack.callback(sshd.wait, 5)
        stack.callback(sshd.terminate)
        for _ in range(50):
            if (d / "pid").exists():
                break
            time.sleep(0.05)

        def forbidden(*_):
            raise AssertionError("competing client entered handoff")

        w.warm_return = forbidden

        def moscow_first(session):
            assert session.poll() is None and claim.read_text() == "socrat-4\n"
            st = claim.stat()
            assert w.coordinated_return() == {
                "mode": "fallback",
                "return_deferred": True,
            } and os.path.samestat(st, claim.stat())

        c._coordinated_return(moscow_first)
        assert not claim.exists()

        def nl_first(session):
            assert session.poll() is None and claim.read_text() == "socrat-2\n"
            st = claim.stat()
            c._coordinated_return(forbidden)
            assert os.path.samestat(st, claim.stat())
            return {"mode": "fallback", "return_deferred": True}

        w.warm_return = nl_first
        assert w.coordinated_return()["return_deferred"] and not claim.exists()
        w.warm_return = lambda _: {"mode": "unexpected"}
        try:
            w.coordinated_return()
        except RuntimeError as err:
            assert "retaining coordinator claim" in str(err)
        else:
            raise AssertionError("ambiguous outcome accepted")
        st = claim.stat()
        assert claim.read_text() == "socrat-2\n"
        w.warm_return = forbidden
        c._coordinated_return(forbidden)
        assert w.coordinated_return()["return_deferred"] and os.path.samestat(
            st, claim.stat()
        )
        print(
            "Both actual clients deferred under the other role; acknowledged aborts released, unknown NL outcome held both participants out"
        )


if __name__ == "__main__":
    main()
