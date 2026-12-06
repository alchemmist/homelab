"""Verify native img-proxy destination, namespace, and privacy policy."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_backend import entries, plain, view
from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.img_proxy import compile_route


def test_img_proxy_admits_only_reviewed_nginx_listener_and_privacy_policy() -> None:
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
                    "servers": [{"url": "http://img-proxy.img-proxy.svc.cluster.local:80"}],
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
        o = next(d for d in changed if (d["kind"], view(d["metadata"])["name"]) == (kind, name))
        if kind == "ConfigMap":
            data = view(o["data"])
            key = next(iter(data))
            data[key] = plain(data[key]) + "\n# changed\n"
        elif kind == "Service":
            view(entries(view(o["spec"])["ports"])[0])["targetPort"] = 8081
        else:
            view(o["metadata"])["namespace"] = "foreign"
        with pytest.raises(ValueError, match="Unsupported img-proxy owner contract"):
            compile_route(changed, catalog)


def test_only_pinned_nginx_config_inherits_the_validated_release_namespace() -> None:
    rows = owner_render(owner="img-proxy")
    catalog = yaml.safe_load(CATALOG.read_text())
    assert [
        (o["kind"], view(o["metadata"])["name"])
        for o in rows
        if "namespace" not in view(o["metadata"])
    ] == [("ConfigMap", "img-proxy-nginx")]
    assert compile_route(rows, catalog)
    for idx, obj in enumerate(rows):
        changed = deepcopy(rows)
        meta = view(changed[idx]["metadata"])
        if "namespace" in view(obj["metadata"]):
            del meta["namespace"]
        else:
            meta["namespace"] = None
        with pytest.raises(ValueError, match="Unsupported img-proxy owner contract"):
            compile_route(changed, catalog)
