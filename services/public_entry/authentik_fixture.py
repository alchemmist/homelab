"""Private observed Authentik routes; deliberately not an Authwall migration."""

import hashlib
import json
import tomllib
from typing import cast

import yaml

from ci.quality.public_web_catalog import CATALOG, ROOT

HOST = "auth.socrat.alchemmist.xyz"
STACK_DIGEST = "1281e59e4332c983588a0b61b47db55f7576f5f7c691e41a3311df568a6c64f3"
PINS = {
    path: digest
    for digest, path in (
        line.split("  ", 1)
        for line in (ROOT / "services/public_entry/authentik_fixture.sha256")
        .read_text()
        .splitlines()
    )
}


def render() -> "dict[str, object]":
    """Render the reviewed Authentik routing graph, not the observed Unrecoverable owner."""
    identity = cast(
        "dict[str, object]",
        cast("dict[str, object]", yaml.safe_load(CATALOG.read_text())["hosts"])["identity"],
    )
    stack = tomllib.loads((ROOT / "kosm.toml").read_text())
    settings = json.dumps(
        {
            "authentik": stack["authentik"],
            "ingressDefaults": stack["defaults"]["ingress"],
            "connection": stack["connections"][stack["authentik"]["database"]["connection"]],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    if hashlib.sha256(settings.encode()).hexdigest() != STACK_DIGEST:
        msg = "unreviewed Authentik stack settings"
        raise ValueError(msg)
    if identity[HOST] != {
        "dns": "managed",
        "tlsSourceName": "authentik-tls",
    } or any(hashlib.sha256((ROOT / p).read_bytes()).hexdigest() != v for p, v in PINS.items()):
        msg = "unreviewed Authentik fixture owner"
        raise ValueError(msg)
    routers: dict[str, object] = {}
    services: dict[str, object] = {}
    for key, svc, m, path, priority in [
        ("root", "authentik-server", "PathPrefix", "/", None),
        ("theme", "socrat-authentik-theme", "PathPrefix", "/-/quiet-mono/v1/", 120),
        ("wall", "authwall", "PathPrefix", "/authwall", 160),
        ("signup", "password-self-service", "Path", "/signup", 160),
        ("signup-slash", "password-self-service", "Path", "/signup/", 160),
        ("signup-flow", "password-self-service", "Path", "/if/flow/socrat-signup/", 160),
        ("signup-script", "password-self-service", "Path", "/signup-validation.js", 160),
        ("password", "password-self-service", "Path", "/change-password", 160),
        ("password-slash", "password-self-service", "Path", "/change-password/", 160),
    ]:
        rule = f"Host(`{HOST}`) && {m}(`{path}`)"
        name = "idp-" + svc
        routers["idp-" + key] = {
            "rule": rule,
            "priority": priority or len(rule.encode()),
            "entryPoints": ["websecure"],
            "tls": {},
            "service": name,
        }
        services[name] = {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [{"url": f"http://{svc}.identity.svc.cluster.local:80"}],
            }
        }
    return {"http": {"routers": routers, "services": services}}
