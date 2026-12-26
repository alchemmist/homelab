"""Offline checks that the closed Harbor and socrat-bot fixtures reject drift.

Each fixture is the reviewed route contract for one host: the tests mutate one
object at a time and require the whole host to be rejected rather than narrowed
to a partial portal.
"""

import subprocess
from copy import deepcopy
from typing import cast

import pytest
import yaml

from ci.quality import closed_socrat_bot_paths as bot
from ci.quality.closed_harbor_paths import (
    HOST,
    compile_fixture,
    owner_command,
    owner_settings,
)
from ci.quality.closed_socrat_bot_paths import NS as BOT_NS
from ci.quality.public_web import CATALOG

type INPUTS = tuple[list[dict[str, object]], dict[str, object]]
ROUTER_COUNT = 5


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded YAML value to its mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[dict[str, object]]":
    """Narrow one decoded YAML value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


@pytest.fixture(scope="module")
def inputs() -> tuple[list[dict[str, object]], dict[str, object]]:
    """Read the owner-rendered Harbor release and the public catalog."""
    docs: list[dict[str, object]] = [
        cast("dict[str, object]", doc)
        for doc in yaml.safe_load_all(
            subprocess.check_output(owner_command(), input=owner_settings(), text=True)
        )
        if doc
    ]
    catalog = cast("dict[str, object]", yaml.safe_load(CATALOG.read_text()))
    return docs, catalog


def test_literal_prefix_and_native_tls_only(inputs: INPUTS) -> None:
    """Harbor compiles to five exact literal-prefix routers and no services."""
    http = _g(compile_fixture(*inputs, source_strict=False)["http"])
    routers = _g(http["routers"])
    services = _g(http["services"])
    assert len(routers) == ROUTER_COUNT
    assert set(services) == {"harbor-portal", "harbor-core"}
    for path in ("/api/", "/service/", "/v2/", "/c/", "/"):
        rule = f"Host(`{HOST}`) && PathPrefix(`{path}`)"
        assert routers["harbor-" + (path.strip("/") or "portal")] == {
            "entryPoints": ["closedsecure"],
            "tls": {},
            "priority": len(rule),
            "rule": rule,
            "service": "harbor-" + ("portal" if path == "/" else "core"),
        }
    for mode in (None, True, 0):
        with pytest.raises(ValueError, match="Harbor"):
            compile_fixture(*inputs, source_strict=cast("bool", mode))


@pytest.mark.parametrize(
    "drift",
    [
        "neighbor",
        "no-prefix",
        "lost-slash",
        "http",
        "opt-out",
        "middleware",
        "service",
        "namespace",
        "catalog",
    ],
)
def test_no_partial_portal_fallback(inputs: INPUTS, drift: str) -> None:
    """Every reviewed drift must reject the whole Harbor host, never part of it."""
    docs, catalog = deepcopy(inputs)
    ing = next(doc for doc in docs if doc["kind"] == "Ingress")
    paths = _l(_g(_l(_g(ing["spec"])["rules"])[0]["http"])["paths"])
    svc = next(
        doc
        for doc in docs
        if doc["kind"] == "Service" and _g(doc["metadata"])["name"] == "harbor-core"
    )
    meta = _g(ing["metadata"])
    if drift == "neighbor":
        docs.append(deepcopy(ing))
    elif drift == "no-prefix":
        paths.pop(0)
    elif drift == "lost-slash":
        paths[2]["path"] = "/v2"
    elif drift == "http":
        _g(meta["annotations"])["traefik.ingress.kubernetes.io/router.entrypoints"] = (
            "web"
        )
    elif drift == "opt-out":
        _g(meta["labels"]).pop("homelab.alchemmist.xyz/public-web")
    elif drift == "middleware":
        _g(meta["annotations"])["traefik.ingress.kubernetes.io/router.middlewares"] = (
            "auth"
        )
    elif drift == "service":
        _l(_g(svc["spec"])["ports"])[0]["targetPort"] = 5000
    elif drift == "namespace":
        _g(svc["metadata"])["namespace"] = "other"
    else:
        _g(_g(catalog["hosts"])["harbor"]).pop(HOST)
    with pytest.raises(ValueError, match="Harbor"):
        compile_fixture(docs, catalog, source_strict=False)


def _mutate_ingress(fault: str, ing: "dict[str, object]") -> None:
    """Apply one reviewed Ingress drift to the rendered bot objects."""
    spec = _g(ing["spec"])
    paths = _l(_g(_l(spec["rules"])[0]["http"])["paths"])
    meta = _g(ing["metadata"])
    if fault == "broader-root":
        paths[1]["pathType"] = "Prefix"
    elif fault == "callback-prefix":
        paths[2]["pathType"] = "Prefix"
    elif fault == "extra-path":
        paths.append(paths[-1])
    elif fault == "backend":
        _g(_g(paths[0]["backend"])["service"])["name"] = "socrat-telegram-relay"
    elif fault == "annotation":
        _g(meta["annotations"])["traefik.ingress.kubernetes.io/router.priority"] = "1"
    elif fault == "no-opt-in":
        _g(meta["labels"])["homelab.alchemmist.xyz/public-web"] = "false"
    elif fault == "tls":
        _l(spec["tls"])[0]["secretName"] = "other"


def _mutate_service(fault: str, svc: "dict[str, object]") -> None:
    """Apply one reviewed Service drift to the rendered bot objects."""
    if fault == "port":
        _l(_g(svc["spec"])["ports"])[0]["targetPort"] = 8080
    elif fault == "selector":
        _g(_g(svc["spec"])["selector"]).pop("app.kubernetes.io/component")


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "broader-root",
        "callback-prefix",
        "extra-path",
        "port",
        "selector",
        "backend",
        "annotation",
        "no-opt-in",
        "mode",
        "tls",
    ],
)
def test_socrat_bot_exact_set_or_no_fixture(fault: "str | None") -> None:
    """The bot compiles only its reviewed exact/prefix set, and nothing else."""
    docs = bot.render()
    catalog = _g(yaml.safe_load(CATALOG.read_text()))
    (ing,) = [doc for doc in docs if doc["kind"] == "Ingress"]
    (svc,) = [
        doc
        for doc in docs
        if doc["kind"] == "Service" and _g(doc["metadata"])["name"] == BOT_NS
    ]
    _mutate_ingress(fault or "", ing)
    _mutate_service(fault or "", svc)
    if fault:
        with pytest.raises(ValueError, match=r"drift|unreviewed"):
            bot.fixture(docs, catalog, strict=fault == "mode")
        return
    config = _g(bot.fixture(docs, catalog, strict=False)["http"])
    routers = _g(config["routers"])
    services = _g(config["services"])
    assert len(routers) == ROUTER_COUNT
    assert set(services) == {"bot"}
    assert cast("str", _g(routers["bot-root"])["rule"]).endswith(" && Path(`/`)")
    assert cast("str", _g(routers["bot-telegram"])["rule"]).endswith(
        " && PathPrefix(`/telegram`)"
    )
    assert cast("str", _g(routers["bot-oauth-callback"])["rule"]).endswith(
        " && Path(`/oauth/callback`)"
    )
