"""Hosted fixture adapter. Use the actual controller activation/cold handoff bodies."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "tools/watchdog/runtime"))
import relay

assert os.geteuid() == 0 and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
d = Path(sys.argv[1]).resolve(); assert d.parent == Path("/tmp") and d.name.startswith("tmp.")
relay.ROOT = d / "state"; relay.ROOT.mkdir(); relay.CONFIG = d / "config.json"
relay.AGENT = "fixture-k3s-worker.service"; relay.NATIVE = "fixture-native-xray.service"
relay.CONFIG.write_text(json.dumps(dict(cluster_public_owner="traefik-direct", verify_cni_release=True,
                                       persistent_witness=True, warm_return_enabled=True)))
helper = str(d / "fixture-io"); original_run = relay.run

def run(cmd, timeout=25, *, check=True):
    if cmd == ["/usr/local/sbin/homelab-vpn-external-probe"]:
        cmd = [helper, "payload"]
    elif cmd[0] == "k3s": cmd = [sys.argv[2], *cmd[1:]]
    return original_run(cmd, timeout, check=check)

relay.run = run
class Fixture(relay.Controller):
    permit = property(lambda self: d/"owner/cluster")
    def prerequisites(self):
        assert (d/"native.json").is_file() and (d/"owner").is_dir()
    def healthy(self):
        return subprocess.run([helper,"payload"]).returncode == 0
    def _sandbox_owner(self):
        return run([helper,"claim"]).stdout.strip()
    def _claimed_probe(self):
        return {"verified_direct_owner": self._sandbox_owner()}
    def released(self):
        run([helper,"free"]); self.cni_gate("released")

c = Fixture(); c.save(mode="kubernetes"); old = c._sandbox_owner()
c.activate("disposable worker withdrawal"); assert c.state["mode"] == "native" and not relay.active(relay.AGENT)
print("controller accepted native with stopped worker", flush=True)
coord = d/"coordinator"; coord.mkdir()
with subprocess.Popen([sys.executable,"-u","-c",'from pathlib import Path; import sys; from tools.watchdog.runtime.coordinator import serve;sys.exit(serve(Path(sys.argv[1]),"socrat-4",sys.stdin.buffer,sys.stdout.buffer))',str(coord)], stdin=subprocess.PIPE,stdout=subprocess.PIPE) as lock:
    try:
        assert lock.stdout.readline() == b"LOCKED\n" and (coord/"transition.claim").is_file()
        c = Fixture(); c._cold_handoff(lock)
        assert c.state["mode"]=="kubernetes" and not c.marker.exists() and c._sandbox_owner()!=old
        lock.stdin.write(b"COMMIT\n"); lock.stdin.flush(); assert lock.stdout.readline()==b"RELEASED\n" and lock.wait(5)==0
    finally: lock.stdin.close()
assert not (coord/"transition.claim").exists()
print("controller accepted cold direct return and released coordinator")
