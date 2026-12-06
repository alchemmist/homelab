from copy import deepcopy

from ci.quality.local_route_provider import matches


def test_blog_only_needs_exact_local_graph():
    rule = "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)"
    graph = {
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
    for mutate in [
        lambda g: g["routers"].update({"monori-frontend@file": {}}),
        lambda g: g["services"].update({"monori-frontend@file": {}}),
        lambda g: g["routers"].update({"blog-www@internal": {}}),
        lambda g: g["routers"]["api@internal"].update(entryPoints=["websecure"]),
        lambda g: g.update(tcpRouters={"legacy@file": {}}),
        lambda g: g["routers"]["blog-www@file"].update(priority=1),
        lambda g: g["routers"]["blog-www@file"].update(middlewares=["other@file"]),
        lambda g: g["services"]["blog-native@file"]["loadBalancer"].update(servers=[]),
        lambda g: g["services"]["blog-native@file"].update(status="disabled"),
    ]:
        changed = deepcopy(graph)
        mutate(changed)
        assert not matches(changed, ["blog"])
