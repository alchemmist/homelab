"""Strictly typed views over the Helm renders and composed fragments an adapter reads.

Rendered Kubernetes documents and composed Traefik fragments are arbitrarily nested
YAML mappings. Under strict mypy a plain ``dict[str, object]`` stops being indexable
one level below its value, so each owner test would otherwise repeat the same
descending casts. The projections those tests share live here: every helper performs
its nested casts once and hands back a typed mapping or scalar, so a test reads the
contract it is pinning instead of the casts, and no ``Any`` or relaxed assertion is
needed anywhere.

This module is test-only support. It carries no product logic, reads no cluster or
network state, and is never imported by an adapter, the route CLI or a manifest.

Doc is a rendered document section, Traefik section entry or
container: an arbitrarily nested YAML mapping whose leaves are
strings, numbers, bools or nested mappings. Section is one composed
Traefik section, e.g. ``http.routers`` or ``http.services``, keyed
by the resource name; ``compose`` already rejected any empty or
non-mapping entry.
"""

from typing import cast

Doc = dict[str, "Doc | object"]

Section = dict[str, Doc]


def section_of(fragment: Doc, name: str) -> Section:
    """Project one section of a composed fragment as a name/spec mapping.

    The entry specs stay ``Doc`` rather than a per-kind TypedDict: these tests pin
    the exact keys and values the adapter must have emitted, and a declared schema
    would let a renamed or dropped key type-check instead of failing.
    """
    return cast("Section", cast("Doc", fragment["http"])[name])


def router_of(fragment: Doc, name: str) -> Doc:
    """Project one composed router by name."""
    return section_of(fragment, "routers")[name]


def load_balancer_of(fragment: Doc, name: str) -> Doc:
    """Project the load balancer of one composed service by name."""
    return cast("Doc", section_of(fragment, "services")[name]["loadBalancer"])


def metadata_name(document: Doc) -> str:
    """Project a rendered document's ``metadata.name``.

    The projection lives here because a ``document["metadata"]["name"]`` chain
    inside a comprehension or comparison does not widen the way an equivalent
    call does; owner tests select documents by kind and name.
    """
    return cast("str", cast("Doc", document["metadata"])["name"])


def path_of(document: Doc, rule: int) -> Doc:
    """Project one rendered Ingress HTTP path entry."""
    rules = cast("list[Doc]", cast("Doc", document["spec"])["rules"])
    return cast("list[Doc]", cast("Doc", rules[rule]["http"])["paths"])[0]


def container_of(document: Doc) -> Doc:
    """Project a rendered Deployment's first application container."""
    pod = cast("Doc", cast("Doc", cast("Doc", document["spec"])["template"])["spec"])
    containers = cast("list[Doc]", pod["containers"])
    return containers[0]


def env_of(container: Doc) -> list[Doc]:
    """Project a rendered container's environment variable list."""
    return cast("list[Doc]", container["env"])


def first_env(container: Doc, name: str) -> Doc:
    """Project the rendered container variable with the given name."""
    return next(entry for entry in env_of(container) if entry["name"] == name)


def secret_ref(variable: Doc) -> Doc:
    """Project the ``valueFrom.secretKeyRef`` of a rendered environment variable."""
    return cast("Doc", cast("Doc", variable["valueFrom"])["secretKeyRef"])
