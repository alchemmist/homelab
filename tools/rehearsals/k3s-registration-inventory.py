#!/usr/bin/env python3
"""Read deployed K3s registration evidence without logging node args or environment."""

import ipaddress
import json
import subprocess
from urllib.parse import urlsplit


def summarize(node):
    ann = node["metadata"].get("annotations", {})
    args = json.loads(ann.get("k3s.io/node-args", "[]"))
    env = json.loads(ann.get("k3s.io/node-env", "{}"))
    urls = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-s", "--server")]
    urls.extend(a.split("=", 1)[1] for a in args if a.startswith("--server="))
    if env.get("K3S_URL"):
        urls.append(env["K3S_URL"])
    endpoints = set()
    for value in urls:
        try:
            u = urlsplit(value)
            addr = ipaddress.ip_address(u.hostname)
            if (
                u.scheme != "https"
                or u.username
                or u.password
                or u.query
                or u.fragment
                or u.path not in ("", "/")
                or u.port != 6443
            ):
                raise ValueError
            endpoints.add(f"{addr}:6443")
        except (ValueError, TypeError):
            endpoints.add("unclassified")
    return node["metadata"]["name"], sorted(endpoints) or ["not-reported"]


if __name__ == "__main__":
    payload = subprocess.check_output(
        [
            "kubectl",
            "--context=Socrat",
            "--request-timeout=8s",
            "get",
            "nodes",
            "-o",
            "json",
        ],
        timeout=12,
    )
    for node in json.loads(payload)["items"]:
        name, endpoints = summarize(node)
        print(name, ", ".join(endpoints))
