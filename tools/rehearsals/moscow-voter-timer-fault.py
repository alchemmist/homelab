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
t0 = time.monotonic()
run("k3s", "crictl", "stop", cid)
s = wait(lambda s: s.get("mode") == "native")
tn = time.monotonic()
run(*k, "create", "cm", "timer-native-write", "--from-literal=value=native-active")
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
    f"timer-only round trip: native +{tn - t0:.1f}s, direct +{tf - t0:.1f}s; API write, new container same sandbox, voter PID unchanged, no claim or marker"
)
