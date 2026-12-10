#!/usr/bin/env python3
"""Read deployed K3s registration evidence without logging node args or environment."""

import ipaddress
import json
import subprocess
from typing import cast
from urllib.parse import urlsplit

K3S_API_PORT = 6443


def unclassified(value: str) -> ValueError:
    """Classify one non-conforming server URL without leaking its content."""
    return ValueError("unclassified", value)


def summarize(node: dict[str, object]) -> tuple[str, list[str]]:
    """Summarize one node's reported K3s server endpoints, nothing else."""
    metadata = cast("dict[str, object]", node["metadata"])
    annotations = cast("dict[str, str]", metadata.get("annotations", {}))
    args = cast("list[str]", json.loads(annotations.get("k3s.io/node-args", "[]")))
    env = cast("dict[str, str]", json.loads(annotations.get("k3s.io/node-env", "{}")))
    urls = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-s", "--server")]
    urls.extend(a.split("=", 1)[1] for a in args if a.startswith("--server="))
    if env.get("K3S_URL"):
        urls.append(env["K3S_URL"])
    endpoints: set[str] = set()
    for value in urls:
        try:
            u = urlsplit(value)
            if not u.hostname:
                raise unclassified(value)
            addr = ipaddress.ip_address(u.hostname)
            if (
                u.scheme != "https"
                or u.username
                or u.password
                or u.query
                or u.fragment
                or u.path not in ("", "/")
                or u.port != K3S_API_PORT
            ):
                raise unclassified(value)
            endpoints.add(f"{addr}:{K3S_API_PORT}")
        except (ValueError, TypeError):
            endpoints.add("unclassified")
    return cast("str", metadata["name"]), sorted(endpoints) or ["not-reported"]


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
