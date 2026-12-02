"""Pure file-provider HTTP composition; never publishes or activates configuration.

Fragments are Traefik dynamic dictionaries. References must resolve inside the
bundle (optionally qualified @file); external providers are not trusted here.
"""

import re
from copy import deepcopy


def compose(fragments: list[dict]) -> dict:
    """Combine disjoint identities, rejecting ambiguous or incomplete graphs."""

    def require(ok):
        if not ok:
            raise ValueError("invalid or unresolved route bundle")

    require(type(fragments) is list and bool(fragments))
    sections = {key: {} for key in ("routers", "services", "serversTransports")}
    for fragment in fragments:
        require(type(fragment) is dict and set(fragment) == {"http"})
        http = fragment["http"]
        require(type(http) is dict and set(http) <= sections.keys())
        # Each requested owner must actually contribute a route. An empty
        # success must not silently withdraw that owner while neighbors survive.
        require(type(http.get("routers")) is dict and bool(http["routers"]))
        for kind, entries in http.items():
            require(type(entries) is dict)
            for name, value in entries.items():
                require(
                    type(name) is str
                    and re.fullmatch(r"[A-Za-z0-9_-]+", name) is not None
                )
                require(
                    name not in sections[kind] and type(value) is dict and bool(value)
                )
                sections[kind][name] = deepcopy(value)

    def resolve(value, kind):
        require(type(value) is str)
        name = value[:-5] if value.endswith("@file") else value
        require(name in sections[kind])
        return name

    edges = {}
    for name, service in sections["services"].items():
        require(len(service) == 1)
        mode = next(iter(service))
        spec = service[mode]
        require(type(spec) is dict)
        edges[name] = []
        if mode == "loadBalancer":
            servers = spec.get("servers")
            require(type(servers) is list and bool(servers))
            for server in servers:
                require(
                    type(server) is dict
                    and type(server.get("url")) is str
                    and bool(server["url"])
                )
            if "serversTransport" in spec:
                resolve(spec["serversTransport"], "serversTransports")
        elif mode in ("weighted", "mirroring"):
            # Transport belongs on the leaf loadBalancer, not a service graph node.
            require("serversTransport" not in spec)
            if mode == "mirroring":
                edges[name].append(resolve(spec.get("service"), "services"))
            children = spec.get("services" if mode == "weighted" else "mirrors", [])
            require(type(children) is list and (bool(children) or mode == "mirroring"))
            for child in children:
                require(type(child) is dict)
                edges[name].append(resolve(child.get("name"), "services"))
        else:
            require(False)
    visiting, done = set(), set()

    def visit(name):
        require(name not in visiting)
        if name in done:
            return
        visiting.add(name)
        for child in edges[name]:
            visit(child)
        visiting.remove(name)
        done.add(name)

    for name in edges:
        visit(name)
    for router in sections["routers"].values():
        resolve(router.get("service"), "services")
        require(type(router.get("rule")) is str and bool(router["rule"].strip()))
        points = router.get("entryPoints")
        require(
            type(points) is list
            and bool(points)
            and all(type(p) is str and p for p in points)
        )
        # This compiler has no approved middleware definitions or external providers.
        require("middlewares" not in router)
        if "tls" in router:
            require(type(router["tls"]) is dict)
        require("websecure" not in points or type(router.get("tls")) is dict)
    return {"http": {key: value for key, value in sections.items() if value}}
