"""Hosted fixture adapter. Use the actual controller activation/cold handoff bodies."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from tools.watchdog.runtime import relay
else:
    sys.path.insert(0, str(Path.cwd() / "tools/watchdog/runtime"))
    import relay


def guard(condition: object, reason: str) -> None:
    """Abort the rehearsal unless its reviewed precondition holds."""
    if not condition:
        raise SystemExit(reason)


guard(
    os.geteuid() == 0 and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted",
    "rehearsal requires the root of a hosted CI runner",
)

REHEARSAL_PARENT = Path("/", "tmp")
d = Path(sys.argv[1]).resolve()
guard(
    d.parent == REHEARSAL_PARENT and d.name.startswith("tmp."),
    "rehearsal directory must be a fresh tmp child of the runner",
)
relay.ROOT = d / "state"
relay.ROOT.mkdir()
relay.CONFIG = d / "config.json"
relay.AGENT = "fixture-k3s-worker.service"
relay.NATIVE = "fixture-native-xray.service"
relay.CONFIG.write_text(
    json.dumps(
        {
            "cluster_public_owner": "traefik-direct",
            "verify_cni_release": True,
            "persistent_witness": True,
            "warm_return_enabled": True,
        }
    )
)
helper = str(d / "fixture-io")
original_run = relay.run


def run(
    args: list[str], timeout: int = 25, *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Route the reviewed relay probes to the disposable fixture helper."""
    if args == ["/usr/local/sbin/homelab-vpn-external-probe"]:
        args = [helper, "payload"]
    elif args[0] == "k3s":
        args = [sys.argv[2], *args[1:]]
    return original_run(args, timeout, check=check)


relay.run = run


class Fixture(relay.Controller):
    """Controller bound to the rehearsal helper and fixture paths."""

    @property
    @override
    def permit(self) -> Path:
        """Path of the fixture cluster port-ownership permit."""
        return d / "owner/cluster"

    @override
    def prerequisites(self) -> None:
        """Require the parked native listener and the reserved owner directory."""
        guard(
            (d / "native.json").is_file() and (d / "owner").is_dir(),
            "fixture baseline files are missing",
        )

    @override
    def healthy(self) -> bool:
        """Report the fixture payload probe verdict."""
        payload_command = [helper, "payload"]
        return subprocess.run(payload_command, check=False).returncode == 0

    @override
    def _sandbox_owner(self) -> str:
        """Return the fixture sandbox identity."""
        return run([helper, "claim"]).stdout.strip()

    @override
    def _claimed_probe(self) -> dict[str, object]:
        """Return the fixture direct-owner claim summary."""
        return {"verified_direct_owner": self._sandbox_owner()}

    @override
    def released(self) -> None:
        """Verify the fixture port release and the CNI gate."""
        run([helper, "free"])
        self.cni_gate("released")


c = Fixture()
c.save(mode="kubernetes")
old = c._sandbox_owner()
c.activate("disposable worker withdrawal")
guard(
    c.state["mode"] == "native" and not relay.active(relay.AGENT),
    "controller did not accept native with the stopped worker",
)
print("controller accepted native with stopped worker", flush=True)
coord = d / "coordinator"
coord.mkdir()
COORDINATOR_BOOT = (
    "from pathlib import Path; import sys; "
    "from tools.watchdog.runtime.coordinator import serve; "
    "sys.exit(serve(Path(sys.argv[1]), 'socrat-4', "
    "sys.stdin.buffer, sys.stdout.buffer))"
)
coordinator_command = [sys.executable, "-u", "-c", COORDINATOR_BOOT, str(coord)]
with subprocess.Popen(coordinator_command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as lock:
    stdin_channel = lock.stdin
    stdout_channel = lock.stdout
    if stdin_channel is None or stdout_channel is None:
        pipes_reason = "coordinator pipes unavailable"
        raise SystemExit(pipes_reason)
    try:
        guard(
            stdout_channel.readline() == b"LOCKED\n" and (coord / "transition.claim").is_file(),
            "coordinator did not lock the transition",
        )
        c = Fixture()
        c._cold_handoff(lock)
        guard(
            c.state["mode"] == "kubernetes" and not c.marker.exists() and c._sandbox_owner() != old,
            "controller did not complete the cold direct return",
        )
        stdin_channel.write(b"COMMIT\n")
        stdin_channel.flush()
        guard(
            stdout_channel.readline() == b"RELEASED\n" and lock.wait(5) == 0,
            "coordinator did not confirm the release",
        )
    finally:
        stdin_channel.close()
guard(
    not (coord / "transition.claim").exists(),
    "coordinator claim outlived the rehearsal",
)
print("controller accepted cold direct return and released coordinator")
