"""The blog owner matches only its exact reviewed local Traefik graph."""

from copy import deepcopy
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

from ci.quality.local_route_provider import matches


def test_blog_only_needs_exact_local_graph() -> None:
    rule = "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)"
    graph: dict[str, object] = {
        "routers": {
            "api@internal": {"entryPoints": ["traefik"]},
            "blog-www@file": {
                "rule": rule,
                "priority": 45,
                "service": "blog-native",
                "entryPoints": ["websecure"],
                "tls": {},
                "status": "enabled",
            },
        },
        "services": {
            "blog-native@file": {
                "status": "enabled",
                "usedBy": ["blog-www@file"],
                "loadBalancer": {
                    "servers": [{"url": "http://blog.blog.svc.cluster.local:80"}],
                    "passHostHeader": True,
                },
            }
        },
    }
    assert matches(graph, ["blog"])
    assert not matches(graph, ["blog", "monori"])
    mutations: list[Callable[[dict[str, object]], None]] = [
        lambda g: cast("dict[str, object]", g["routers"]).update({"monori-frontend@file": {}}),
        lambda g: cast("dict[str, object]", g["services"]).update({"monori-frontend@file": {}}),
        lambda g: cast("dict[str, object]", g["routers"]).update({"blog-www@internal": {}}),
        lambda g: cast(
            "dict[str, object]", cast("dict[str, object]", g["routers"])["api@internal"]
        ).update(entryPoints=["websecure"]),
        lambda g: cast("dict[str, object]", g["routers"]).update({"api@internal": None}),
        lambda g: cast("dict[str, object]", g["routers"]).update({"api@internal": {}}),
        lambda g: g.update({"tcpRouters": cast("object", {"legacy@file": {}})}),
        lambda g: cast(
            "dict[str, object]", cast("dict[str, object]", g["routers"])["blog-www@file"]
        ).update(priority=1),
        lambda g: cast(
            "dict[str, object]", cast("dict[str, object]", g["routers"])["blog-www@file"]
        ).update(middlewares=["other@file"]),
        lambda g: cast(
            "dict[str, object]",
            cast(
                "dict[str, object]",
                cast("dict[str, object]", g["services"])["blog-native@file"],
            )["loadBalancer"],
        ).update(servers=[]),
        lambda g: cast(
            "dict[str, object]", cast("dict[str, object]", g["services"])["blog-native@file"]
        ).update(status="disabled"),
    ]
    for mutate in mutations:
        changed = deepcopy(graph)
        mutate(changed)
        assert not matches(changed, ["blog"])
