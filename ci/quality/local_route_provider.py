"""Check a local v3.7.19 /api/rawdata sample; never query a controller or app.

INTERNAL contains only loopback management objects from the
disposable v3.7.19 invocation.
"""

import argparse
import json
import sys

OWNERS = {
    "blog": ("blog-www", "blog-native", "www.alchemmist.xyz", "blog"),
    "monori": ("monori-frontend", "monori-frontend", "monori.alchemmist.xyz", "monori"),
}
INTERNAL = {
    "routers": {"api@internal", "dashboard@internal"},
    "services": {"api@internal", "dashboard@internal", "noop@internal"},
    "middlewares": {"dashboard_redirect@internal", "dashboard_stripprefix@internal"},
}
LIMIT = 1024 * 1024


def matches(data, owners):
    """Independent two-owner fixture contract, not a general Traefik validator."""
    if not owners or len(set(owners)) != len(owners) or not set(owners) <= OWNERS.keys():
        return False
    try:
        routers, services = {}, {}
        for owner in owners:
            router, service, host, backend = OWNERS[owner]
            rule = f"Host(`{host}`) && PathPrefix(`/`)"
            url = f"http://{backend}.{backend}.svc.cluster.local:80"
            r = data["routers"][router + "@file"]
            s = data["services"][service + "@file"]
            if not (
                r["rule"] == rule
                and r["priority"] == len(rule.encode())
                and r["service"] == service
                and r["entryPoints"] == ["websecure"]
                and r["tls"] == {}
                and "middlewares" not in r
                and r["status"] == "enabled"
                and s["status"] == "enabled"
                and s["usedBy"] == [router + "@file"]
                and s["loadBalancer"]["servers"] == [{"url": url}]
                and s["loadBalancer"]["passHostHeader"] is True
                and "serversTransport" not in s["loadBalancer"]
            ):
                return False
            routers[router + "@file"] = r
            services[service + "@file"] = s
        for section, entries in data.items():
            if not isinstance(entries, dict):
                return False
            expected = {"routers": routers, "services": services}.get(section, {})
            other = {k for k in entries if not k.endswith("@file")}
            if not other <= INTERNAL.get(section, set()):
                return False
            if section == "routers" and any(
                entries[k].get("entryPoints") != ["traefik"] for k in other
            ):
                return False
            if {k for k in entries if k.endswith("@file")} != expected.keys():
                return False
    except (AttributeError, KeyError, TypeError):
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owners", nargs="+", choices=tuple(OWNERS))
    owners = parser.parse_args().owners
    sample = sys.stdin.buffer.read(LIMIT + 1)
    try:
        ok = len(sample) <= LIMIT and matches(json.loads(sample), owners)
    except (ValueError, RecursionError):
        ok = False
    print("local-provider-graph-observed" if ok else "local-provider-graph-unconfirmed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
