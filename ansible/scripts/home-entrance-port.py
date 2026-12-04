#!/usr/bin/env python3
"""Stage or switch only HOME TCP/443 on the existing k3s HelmChartConfig.

Default prints the bounded delta without writing. Use --apply only after a fresh
server dry-run; `stage` is also the rollback from `live` (old 8443 retained).
"""

import argparse
import json
import subprocess

import yaml

ARGS = [
    "--entryPoints.web.asDefault=true",
    "--entryPoints.websecure.asDefault=true",
    "--entryPoints.sharedweb.address=:19443/tcp",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["stage", "live"])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    k = ["kubectl", "--context=Socrat", "--request-timeout=12s", "-n", "kube-system"]
    name = "traefik"
    obj = json.loads(
        subprocess.check_output(k + ["get", "helmchartconfig", name, "-o", "json"])
    )
    content = obj["spec"]["valuesContent"]
    values = yaml.safe_load(content)
    extra = values.setdefault("additionalArguments", [])
    ports = values.setdefault("ports", {})
    secure = ports.setdefault("websecure", {})
    owned = any(a in extra for a in ARGS)
    assert not owned or all(a in extra for a in ARGS)
    assert all(
        not any(
            a.lower().startswith(x.split("=")[0].lower() + "=") and a != x
            for a in extra
        )
        for x in ARGS
    )
    assert secure.get("targetPort", "websecure") in ("websecure", 19443)
    assert not secure.get("http3", {}).get("enabled")
    assert values["service"]["spec"]["externalTrafficPolicy"] == "Local"
    if args.stage == "live" and not owned:
        raise ValueError("stage and wire-check 19443 first")
    if not owned:
        extra.extend(ARGS)
    if args.stage == "stage":
        secure.pop("targetPort", None)
    else:
        secure["targetPort"] = 19443
    if not secure:
        ports.pop("websecure")
    if not ports:
        values.pop("ports")
    if yaml.safe_load(content) == values:
        print("already at desired stage")
        return
    patch = [
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": obj["metadata"]["resourceVersion"],
        },
        {
            "op": "replace",
            "path": "/spec/valuesContent",
            "value": yaml.safe_dump(values, sort_keys=False),
        },
    ]
    command = k + [
        "patch",
        "helmchartconfig",
        name,
        "--type=json",
        "--patch-file=/dev/stdin",
        "-o",
        "name",
    ]
    data = json.dumps(patch).encode()
    subprocess.run(command + ["--dry-run=server"], input=data, check=True)
    print(
        "HOME existing websecure target:",
        secure.get("targetPort", "websecure"),
        "stage:",
        args.stage,
    )
    if args.apply:
        subprocess.run(command, input=data, check=True)


if __name__ == "__main__":
    main()
