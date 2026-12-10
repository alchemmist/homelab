"""Render the single disposable Pod; no production API or host paths."""

import json
import sys

root, image, *flags = sys.argv[1:]
mounts = [
    ("entry", "/entry", "Directory"),
    ("owner", "/run/vpn-owner", "Directory"),
    ("gate", "/run/gate", "File"),
]
print(
    json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": "fixture-direct"},
            "spec": {
                "nodeName": "fixture-worker",
                "hostNetwork": True,
                "automountServiceAccountToken": False,
                "volumes": [
                    {"name": n, "hostPath": {"path": root + "/" + n, "type": t}}
                    for n, _, t in mounts
                ],
                "containers": [
                    {
                        "name": "direct",
                        "image": image,
                        "command": ["/run/gate"],
                        "args": flags,
                        "volumeMounts": [
                            {"name": n, "mountPath": p, "readOnly": True} for n, p, _ in mounts
                        ],
                        "securityContext": {
                            "runAsUser": 0,
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": True,
                            "capabilities": {
                                "drop": ["ALL"],
                                "add": ["NET_BIND_SERVICE", "SETGID", "SETUID"],
                            },
                        },
                    }
                ],
            },
        }
    )
)
