"""Check a local v3.7.19 /api/rawdata sample; never query a controller or app.

INTERNAL contains only loopback management objects from the
disposable v3.7.19 invocation.
"""

import argparse
import json
import sys
from typing import cast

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


def _internal_router(value: object) -> bool:
    """Only a mapping explicitly bound to the local management entry point is internal."""
    return isinstance(value, dict) and value.get("entryPoints") == ["traefik"]


def matches(data: object, owners: "list[str]") -> bool:
    """Independent two-owner fixture contract, not a general Traefik validator."""
    if not owners or len(set(owners)) != len(owners) or not set(owners) <= OWNERS.keys():
        return False
    if not isinstance(data, dict):
        return False
    document: dict[str, object] = data
    try:
        routers: dict[str, object] = {}
        services: dict[str, object] = {}
        for owner in owners:
            router, service, host, backend = OWNERS[owner]
            rule = f"Host(`{host}`) && PathPrefix(`/`)"
            url = f"http://{backend}.{backend}.svc.cluster.local:80"
            r = cast(
                "dict[str, object]",
                cast("dict[str, object]", document["routers"])[router + "@file"],
            )
            s = cast(
                "dict[str, object]",
                cast("dict[str, object]", document["services"])[service + "@file"],
            )
            load_balancer = cast("dict[str, object]", s["loadBalancer"])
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
                and load_balancer["servers"] == [{"url": url}]
                and load_balancer["passHostHeader"] is True
                and "serversTransport" not in load_balancer
            ):
                return False
            routers[router + "@file"] = r
            services[service + "@file"] = s
        for section, entries in document.items():
            expected = {"routers": routers, "services": services}.get(section, {})
            ok_section = (
                isinstance(entries, dict)
                and {k for k in entries if not k.endswith("@file")} <= INTERNAL.get(section, set())
                and not (
                    section == "routers"
                    and any(
                        not _internal_router(entries[k])
                        for k in entries
                        if not k.endswith("@file")
                    )
                )
                and {k for k in entries if k.endswith("@file")} == set(expected.keys())
            )
            if not ok_section:
                return False
    except (AttributeError, KeyError, TypeError):
        return False
    return True


def main() -> int:
    """Match one stdin raw-data sample against the owners named on argv."""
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
