"""Private LiteLLM render: two native aliases and a separately owned branding prefix."""

import hashlib
import json

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import CATALOG, ROOT

PRIMARY = "llm.alchemmist.xyz"
ALIAS = "litellm.socrat.alchemmist.xyz"
DRIFT = "unreviewed LiteLLM inputs"
APPS = {
    "litellm": "aa94f86867ae920eaad767bdc890c56fcde0b0af9e38a9551ff2b0870cd1a207",
    "litellm-infra": "47bd60bf5b6507892d6194b4f1586d36d080302331663beb03306b758e93b76a",
}
RENDERS = (
    (
        "litellm",
        "charts/litellm",
        "deploy/platform/litellm/values.yaml",
        "27b15dba0d8ca4994334a4f7a299446263d3b7d383b4f2e016ec4cfb2a3801d4",
    ),
    (
        "litellm-public-entry",
        "deploy/platform/litellm/public-entry",
        None,
        "1eeb8b67f9ee9c12840bf73fb559d7db67a47d6c297ae289567157beba1c603d",
    ),
    (
        "litellm-infra",
        "charts/litellm-infra",
        None,
        # Refreshed for the `require-existing-branding` initContainer resource bound.
        # Sole rendered delta: that initContainer gained
        # `resources: {requests: {cpu: 5m, memory: 16Mi}, limits: {cpu: 100m, memory: 64Mi}}`.
        # Old digest `11389a8fe87472f67b588a6625626bb1f2437ad01054890908facf1c6feb822d`.
        "9f0f3dae0a9a11afbb06c5847a55b57c0dc9aebd3b8bdda62a16ee4704b0eaa1",
    ),
)


def digest(obj: object) -> str:
    """Canonicalise an already-parsed object so key order never affects the digest."""
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def render() -> dict:
    """Never run the migration Job, sync either Application or retrieve credentials."""
    for app, pin in APPS.items():
        spec = yaml.safe_load((ROOT / f"deploy/argocd/apps/{app}.yaml").read_text())["spec"]
        if digest({k: spec[k] for k in ("source", "sources", "destination") if k in spec}) != pin:
            raise ValueError(DRIFT)
    for release, chart, values, pin in RENDERS:
        args = ["helm", "template", release, str(ROOT / chart), "-n", "llm"]
        if values:
            args.extend(["-f", str(ROOT / values)])
        if digest(list(yaml.safe_load_all(command(args).stdout))) != pin:
            raise ValueError(DRIFT)
    catalog = yaml.safe_load(CATALOG.read_text())["hosts"]["llm"]
    for h, pin in [
        (PRIMARY, "litellm-public-tls"),
        (ALIAS, "public-web-litellm-alias-tls"),
    ]:
        if catalog.get(h) != {"dns": "managed", "tlsSourceName": pin}:
            raise ValueError(DRIFT)
    routers = {}
    for name, host, path, svc in [
        ("primary", PRIMARY, "/", "litellm"),
        ("alias", ALIAS, "/", "litellm"),
        ("branding", PRIMARY, "/branding/", "litellm-branding"),
    ]:
        rule = f"Host(`{host}`) && PathPrefix(`{path}`)"
        routers["litellm-" + name] = {
            "rule": rule,
            "entryPoints": ["websecure"],
            "tls": {},
            "priority": len(rule.encode()),
            "service": svc,
        }
    return {
        "http": {
            "routers": routers,
            "services": {
                s: {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": f"http://{s}.llm.svc.cluster.local:{port}"}],
                    }
                }
                for s, port in [("litellm", 4000), ("litellm-branding", 8080)]
            },
        }
    }
