"""Private observed Authentik routes; deliberately not an Authwall migration."""

import hashlib

import yaml

from ci.quality.public_web_catalog import CATALOG, ROOT

HOST = "auth.socrat.alchemmist.xyz"
PINS = {
    path: digest
    for digest, path in (
        line.split("  ", 1)
        for line in (ROOT / "services/public_entry/authentik_fixture.sha256")
        .read_text()
        .splitlines()
    )
}


def render() -> dict:
    if yaml.safe_load(CATALOG.read_text())["hosts"]["identity"][HOST] != {
        "dns": "managed",
        "tlsSourceName": "authentik-tls",
    } or any(
        hashlib.sha256((ROOT / p).read_bytes()).hexdigest() != v
        for p, v in PINS.items()
    ):
        raise ValueError("unreviewed Authentik fixture owner")
    routers = {}
    services = {}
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
