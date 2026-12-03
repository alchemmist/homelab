"""Private observed Authentik routes; deliberately not an Authwall migration."""

import hashlib

import yaml

from ci.quality.public_web_catalog import CATALOG, ROOT

HOST = "auth.socrat.alchemmist.xyz"
PINS = {
    "deploy/argocd/apps/authentik.yaml": "1d43a824c147ca6ea0fd102d74ebaa04d7defd2fd1167004b77e5980177edf41",
    "deploy/argocd/apps/password-self-service.yaml": "e45818e28f050153a8fb70d829a84cca49a0bd2ae3c2e9c28dd6fd38d5fc71ab",
    "charts/authentik/templates/server/ingress.yaml": "39c9e8ffa47969857fa75bc96ab18a8cfca8ee6b9899b251dc5e50f772f8ea92",
    "charts/authentik/templates/server/service.yaml": "2f90935a53ca83bcb7ffcb82d8371a53c2015b5d51be6b928a3473de315ab2aa",
    "deploy/platform/authentik/values.yaml": "a168bf51f1d650b8433d95124a57efb328b83b1be3e5d5b49fe0dc051456dcaa",
    "charts/password-self-service/templates/resources.yaml": "da690bd5f3967b45ec2b41c81dcbf7ddd426f3ee26c842e7bdfe4cbc0ef00d1c",
    "ansible/roles/authentik/files/branding_static.py": "fcc7420e63bc073f7786cfa0b568d7e9d9d845e7b99b3b75baceea2cbd625a18",
    "charts/authwall/templates/app.yaml": "bb0c29812c9544924fc25b233926011935470c512ea57aba0a29d9d0d82c8516",
    "charts/authwall/values.yaml": "126ce880fc0c0e1effb73210540ca0a8ec0801c25a334cce42866ea548166106",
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
