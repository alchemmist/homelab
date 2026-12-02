from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.img_proxy import compile_route


def test_img_proxy_admits_only_reviewed_nginx_listener_and_privacy_policy():
    rows = owner_render(owner="img-proxy")
    catalog = yaml.safe_load(CATALOG.read_text())
    rule = "Host(`img.alchemmist.xyz`) && PathPrefix(`/`)"
    assert compile_route(rows, catalog)["http"] == {
        "routers": {
            "img_proxy-root": {
                "entryPoints": ["websecure"],
                "rule": rule,
                "priority": len(rule.encode()),
                "tls": {},
                "service": "img_proxy-nginx",
            }
        },
        "services": {
            "img_proxy-nginx": {
                "loadBalancer": {
                    "passHostHeader": True,
                    "servers": [
                        {"url": "http://img-proxy.img-proxy.svc.cluster.local:80"}
                    ],
                }
            }
        },
    }
    for kind, name in [
        ("ConfigMap", "img-proxy-nginx"),
        ("ConfigMap", "img-proxy-service-vpn"),
        ("Service", "img-proxy"),
        ("ServiceAccount", "img-proxy"),
    ]:
        changed = deepcopy(rows)
        o = next(
            d for d in changed if (d["kind"], d["metadata"]["name"]) == (kind, name)
        )
        if kind == "ConfigMap":
            key = next(iter(o["data"]))
            o["data"][key] += "\n# changed\n"
        elif kind == "Service":
            o["spec"]["ports"][0]["targetPort"] = 8081
        else:
            o["metadata"]["namespace"] = "foreign"
        with pytest.raises(ValueError):
            compile_route(changed, catalog)


def test_only_pinned_nginx_config_inherits_the_validated_release_namespace():
    rows = owner_render(owner="img-proxy")
    catalog = yaml.safe_load(CATALOG.read_text())
    assert [
        (o["kind"], o["metadata"]["name"])
        for o in rows
        if "namespace" not in o["metadata"]
    ] == [("ConfigMap", "img-proxy-nginx")]
    assert compile_route(rows, catalog)
    for idx, obj in enumerate(rows):
        changed = deepcopy(rows)
        meta = changed[idx]["metadata"]
        if "namespace" in obj["metadata"]:
            del meta["namespace"]
        else:
            meta["namespace"] = None
        with pytest.raises(ValueError):
            compile_route(changed, catalog)
