#!/usr/bin/env python3
"""Read-only identity inventory. Never reads shadow, private keys, tokens or Secrets."""

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from typing import cast

HOSTS = {
    "socrat-0": [
        "-o",
        "Hostname=109.173.40.247",
        "-o",
        "HostKeyAlias=[socrat.alchemmist.xyz]:2222",
        "socrat-0",
    ],
    "socrat-1": ["socrat-1"],
    "socrat-2": ["socrat-2"],
    "socrat-3": ["socrat-3"],
}
PROBE = r"""
import grp,json,os,pwd,subprocess
users=[]
for p in pwd.getpwall():
 if p.pw_uid == 0 or (1000 <= p.pw_uid < 65534):
  path=p.pw_dir+'/.ssh/authorized_keys'
  keys={'readable':os.access(path,os.R_OK),'exists':os.path.exists(path)}
  if keys['readable']:
   x=subprocess.run(['ssh-keygen','-lf',path],text=True,capture_output=True)
   keys['fingerprints']=[line.split()[1] for line in x.stdout.splitlines() if len(line.split())>1]
  users.append({'name':p.pw_name,'uid':p.pw_uid,'shell':p.pw_shell,'home':p.pw_dir,
   'groups':[g.gr_name for g in grp.getgrall() if p.pw_name in g.gr_mem or g.gr_gid==p.pw_gid],
   'authorizedKeys':keys})
m=dict(x.split(':',1) for x in open('/proc/meminfo'))
storage='/var/lib/rancher/k3s/storage'
if not os.path.isdir(storage):storage='/'
d=os.statvfs(storage)
sudo=subprocess.run(['sudo','-n','true'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
print(json.dumps({'users':users,'passwordlessPrivilege':sudo,
 'availableMemoryMiB':int(m['MemAvailable'].split()[0])//1024,
 'storagePath':storage,'freeStorageGiB':round(d.f_bavail*d.f_frsize/1024**3,1),
 'uninspected':['password hashes','sudoers effective policy',
  'active WireGuard peer state','other unreadable authorized_keys']}))
"""


def _nested(value: object, *keys: str) -> dict[str, object]:
    """Walk a chain of string keys through nested JSON objects."""
    current: object = value
    for key in keys:
        if not isinstance(current, dict):
            msg = f"Expected a JSON object at {key!r}"
            raise TypeError(msg)
        current = current[key]
    if not isinstance(current, dict):
        msg = f"Expected a JSON object at {keys[-1]!r}"
        raise TypeError(msg)
    return cast("dict[str, object]", current)


def _field(value: object, *keys: str, default: object = None) -> object:
    """Index a chain of keys through nested JSON objects, returning default if missing."""
    current: object = value
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def _items(data: object, key: str = "items") -> list[dict[str, object]]:
    """Return the named list from a Kubernetes JSON envelope."""
    if not isinstance(data, dict):
        msg = "Kubernetes list response is not a JSON object"
        raise TypeError(msg)
    raw = data.get(key)
    if not isinstance(raw, list):
        msg = f"Kubernetes JSON response has no {key!r} array"
        raise TypeError(msg)
    return cast("list[dict[str, object]]", raw)


def remote(host: str, command: str) -> str:
    """Perform the remote operation."""
    return subprocess.check_output(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            *HOSTS[host],
            command,
        ],
        text=True,
        timeout=90,
    )


def collect() -> dict[str, object]:
    """Perform the collect operation.

    Secret objects are never inspected, and raw Pod environment
    variables are never emitted.
    """
    import shlex

    nodes: dict[str, object] = {}
    for host in HOSTS:
        try:
            nodes[host] = json.loads(remote(host, "python3 -c " + shlex.quote(PROBE)))
        except (subprocess.SubprocessError, ValueError, OSError):
            nodes[host] = {"inspectionFailed": True}
    prefix = "env K3S_CONFIG_FILE=/dev/null kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "
    bindings: dict[str, object] = {}
    for kind in ["clusterrolebindings", "rolebindings"]:
        binding_data = json.loads(remote("socrat-0", prefix + "get " + kind + " -A -o json"))
        bindings[kind] = [
            {
                "name": _field(x, "metadata", "name"),
                "namespace": _field(x, "metadata", "namespace"),
                "roleRef": x["roleRef"],
                "subjects": x.get("subjects", []),
            }
            for x in _items(binding_data)
        ]
    deployment_data = json.loads(remote("socrat-0", prefix + "get deployments -A -o json"))
    applications: list[object] = [
        {
            "namespace": _field(d, "metadata", "namespace"),
            "name": _field(d, "metadata", "name"),
            "images": [
                str(c["image"])
                for c in _items(_nested(d, "spec", "template", "spec"), "containers")
            ],
        }
        for d in _items(deployment_data)
    ]
    node_data = json.loads(remote("socrat-0", prefix + "get nodes -o json"))
    node_conditions: dict[str, object] = {
        str(_field(n, "metadata", "name")): _field(n, "status", "conditions")
        for n in _items(node_data)
    }
    return {
        "observedAt": datetime.now(UTC).isoformat(),
        "nodes": nodes,
        "kubernetesBindings": bindings,
        "applications": applications,
        "nodeConditions": node_conditions,
    }


def main() -> bool:
    """Run the command-line entry point."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True)
    args = p.parse_args()
    result = collect()
    fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    nodes = cast("dict[str, object]", result["nodes"])
    failed = [
        name
        for name, state in nodes.items()
        if isinstance(state, dict) and state.get("inspectionFailed")
    ]

    print("Identity audit saved privately; failed hosts: " + (", ".join(failed) or "none"))
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
