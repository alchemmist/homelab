"""Pure file-provider HTTP composition; never publishes or activates configuration.

Fragments are Traefik dynamic dictionaries. References must resolve inside the
bundle (optionally qualified @file); external providers are not trusted here.
"""

import re
from copy import deepcopy

Obj = dict[str, object]
Sections = dict[str, dict[str, Obj]]
ERROR = "invalid or unresolved route bundle"


def _mapping(value: object) -> Obj:
    if type(value) is not dict or not all(type(k) is str for k in value):
        raise ValueError(ERROR)
    return value


def _items(value: object) -> list[object]:
    if type(value) is not list:
        raise ValueError(ERROR)
    return value


def _collect(fragments: object) -> Sections:
    sections: Sections = {k: {} for k in ("routers", "services", "serversTransports")}
    for fragment in _items(fragments):
        root = _mapping(fragment)
        if set(root) != {"http"}:
            raise ValueError(ERROR)
        http = _mapping(root["http"])
        if not _mapping(http.get("routers")) or not http.keys() <= sections.keys():
            raise ValueError(ERROR)
        for kind, entries in http.items():
            for name, value in _mapping(entries).items():
                spec = _mapping(value)
                if (
                    not re.fullmatch(r"[A-Za-z0-9_-]+", name)
                    or not spec
                    or name in sections[kind]
                ):
                    raise ValueError(ERROR)
                sections[kind][name] = deepcopy(spec)
    if not sections["routers"]:
        raise ValueError(ERROR)
    return sections


def _resolve(value: object, section: dict[str, Obj]) -> str:
    if type(value) is not str or (name := value.removesuffix("@file")) not in section:
        raise ValueError(ERROR)
    return name


def _leaf(spec: Obj, sections: Sections) -> None:
    servers = _items(spec.get("servers"))
    if not servers:
        raise ValueError(ERROR)
    for server in servers:
        url = _mapping(server).get("url")
        if type(url) is not str or not url:
            raise ValueError(ERROR)
    if "serversTransport" in spec:
        _resolve(spec["serversTransport"], sections["serversTransports"])


def _children(service: Obj, sections: Sections) -> list[str]:
    if len(service) != 1:
        raise ValueError(ERROR)
    mode, raw = next(iter(service.items()))
    spec = _mapping(raw)
    if mode == "loadBalancer":
        _leaf(spec, sections)
        return []
    if mode not in ("weighted", "mirroring") or "serversTransport" in spec:
        raise ValueError(ERROR)
    services = sections["services"]
    children = _items(spec.get("services" if mode == "weighted" else "mirrors", []))
    if mode == "weighted" and not children:
        raise ValueError(ERROR)
    primary = [_resolve(spec.get("service"), services)] if mode == "mirroring" else []
    return primary + [
        _resolve(_mapping(child).get("name"), services) for child in children
    ]


def n8n_password_deny() -> Obj:
    """The only internal provider reference admitted: no request reaches n8n."""
    return {
        "service": "noop@internal",
        "tls": {},
        "entryPoints": ["websecure"],
        "rule": "Host(`n8n.socrat.alchemmist.xyz`) && Method(`POST`) && PathRegexp(`(?i)^/rest/login/?$`)",
        "priority": 300,
    }


def _routers(sections: Sections) -> None:
    for name, router in sections["routers"].items():
        if name == "n8n-password-deny" and router == n8n_password_deny():
            continue
        _resolve(router.get("service"), sections["services"])
        rule = router.get("rule")
        points = _items(router.get("entryPoints"))
        if type(rule) is not str or not rule.strip() or "middlewares" in router:
            raise ValueError(ERROR)
        if not points or not all(type(p) is str and p for p in points):
            raise ValueError(ERROR)
        if ("tls" in router or "websecure" in points) and type(
            router.get("tls")
        ) is not dict:
            raise ValueError(ERROR)


def compose(fragments: object) -> dict[str, Sections]:
    """Copy reviewed fragments only after all HTTP references resolve without cycles."""
    sections = _collect(fragments)
    edges = {k: _children(v, sections) for k, v in sections["services"].items()}
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(name: str) -> None:
        if name in visiting:
            raise ValueError(ERROR)
        if name not in done:
            visiting.add(name)
            for child in edges[name]:
                visit(child)
            visiting.remove(name)
            done.add(name)

    for name in edges:
        visit(name)
    _routers(sections)
    return {"http": {key: value for key, value in sections.items() if value}}
