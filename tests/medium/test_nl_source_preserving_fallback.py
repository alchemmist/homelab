"""The fallback router stays exclusive to the staged entry and loopback sender."""

import subprocess
from pathlib import Path

import yaml


def test_fallback_is_exclusive_to_the_staged_entry_and_loopback_sender() -> None:
    """Keep the loopback sender admitted only while the fallback entry is staged."""
    command = [
        "helm",
        "template",
        "traefik-edge",
        "charts/traefik-edge",
        "-f",
        "deploy/public-web/entrances.yaml",
    ]
    for enabled in (False, True):
        docs = list(
            yaml.safe_load_all(
                subprocess.check_output(
                    [*command, "--set", f"nlLoopback.enabled={str(enabled).lower()}"]
                )
            )
        )
        dep = next(d for d in docs if d["kind"] == "Deployment")
        args = dep["spec"]["template"]["spec"]["containers"][0]["args"]
        trust = [a for a in args if "proxyprotocol" in a.lower()]
        assert trust == (
            ["--entrypoints.websecure.proxyprotocol.trustedips=127.0.0.1/32"] if enabled else []
        )
        if enabled:
            data = next(d["data"] for d in docs if "routes.yaml" in d.get("data", {}))
            tcp = yaml.safe_load(data["routes.yaml"])["tcp"]
            assert tcp["services"]["local-entrance"]["loadBalancer"]["servers"] == [
                {"address": "local-entrance.public-entry-private.svc.cluster.local.:443"}
            ]
            fallback = tcp["routers"]["legacy-sni"]
            assert fallback == {
                "entryPoints": ["nl-loopback"],
                "rule": "HostSNI(`*`)",
                "priority": 1,
                "service": "legacy-sni",
                "tls": {"passthrough": True},
            }
            assert tcp["services"]["legacy-sni"]["loadBalancer"] == {
                "proxyProtocol": {"version": 2},
                "servers": [{"address": "127.0.0.1:443"}],
            }
            catalog = yaml.safe_load(Path("deploy/public-web/entrances.yaml").read_text())
            expected = {
                f"HostSNI(`{host}`)"
                for rows in catalog["hosts"].values()
                for host, row in rows.items()
                if row["dns"] == "managed" and row.get("route", "web") == "web"
            }
            assert set(tcp["routers"]["nl-managed"]["rule"].split(" || ")) == expected
