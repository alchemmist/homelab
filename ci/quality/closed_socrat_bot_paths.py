"""Compile a loopback-only HTTP route fixture, not a public listener or egress grant."""

from typing import cast

import yaml

from ci.quality.common import command
from ci.quality.public_path_rule import source_priority
from ci.quality.public_web import CATALOG, ROOT

NS = "socrat-bot"
HOST = "bot.socrat.alchemmist.xyz"
PORT = 8080
TARGET = 8082
SELECTOR = {
    "app.kubernetes.io/name": NS,
    "app.kubernetes.io/instance": NS,
    "app.kubernetes.io/component": "bot",
}
PATHS = [
    ("/telegram", "Prefix"),
    ("/", "Exact"),
    ("/oauth/callback", "Exact"),
    ("/admin/tokens", "Prefix"),
    ("/api/v1", "Prefix"),
]


def render() -> "list[dict[str, object]]":
    """Render the pinned bot chart with reviewed public exposure enabled."""
    app = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / "deploy/argocd/apps/socrat-bot.yaml").read_text()),
    )
    chart = ROOT / "charts/socrat-bot"
    values = "../../deploy/socrat-bot/values.yaml"
    source = {
        "repoURL": "https://github.com/alchemmist/homelab.git",
        "targetRevision": "main",
        "path": "charts/socrat-bot",
        "helm": {
            "releaseName": NS,
            "valueFiles": [values],
            "parameters": [{"name": "publicWeb", "value": "true"}],
        },
    }
    spec = cast("dict[str, object]", app["spec"])
    if spec["source"] != source or spec["destination"] != {
        "namespace": NS,
        "server": "https://kubernetes.default.svc",
    }:
        msg = "unexpected release inputs"
        raise ValueError(msg)
    result = command(
        [
            "helm",
            "template",
            NS,
            str(chart),
            "-n",
            NS,
            "-f",
            str(chart / values),
            "--set-string",
            "publicWeb=true",
        ],
        timeout=15,
    )
    return cast(
        "list[dict[str, object]]",
        [obj for obj in yaml.safe_load_all(result.stdout) if obj],
    )


def fixture(
    objects: "list[dict[str, object]]", catalog: "dict[str, object]", *, strict: bool
) -> "dict[str, object]":
    """Verify the rendered bot objects and compile the closed literal-prefix graph."""
    hosts = cast("dict[str, object]", catalog["hosts"])
    if strict is not False or hosts[NS] != {
        HOST: {"dns": "managed", "tlsSourceName": "socrat-bot-tls"}
    }:
        msg = "unreviewed host or prefix mode"
        raise ValueError(msg)
    (ing,) = [o for o in objects if o["kind"] == "Ingress"]
    m = cast("dict[str, object]", ing["metadata"])

    def wanted(o: "dict[str, object]") -> bool:
        """Match only the bot owner's named and namespaced objects."""
        meta = cast("dict[str, object]", o["metadata"])
        return meta["name"] == NS and meta["namespace"] == NS

    paths: list[dict[str, object]] = [
        {"path": p, "pathType": k, "backend": {"service": {"name": NS, "port": {"number": PORT}}}}
        for p, k in PATHS
    ]
    labels = cast("dict[str, object]", m["labels"])
    if (
        not wanted(ing)
        or m["annotations"] != {"cert-manager.io/cluster-issuer": "letsencrypt-http01"}
        or labels.get("homelab.alchemmist.xyz/public-web") != "true"
        or ing["spec"]
        != {
            "ingressClassName": "traefik",
            "tls": [{"hosts": [HOST], "secretName": "socrat-bot-tls"}],
            "rules": [{"host": HOST, "http": {"paths": paths}}],
        }
    ):
        msg = "bot Ingress drift"
        raise ValueError(msg)
    (svc,) = [o for o in objects if o["kind"] == "Service" and wanted(o)]
    (dep,) = [o for o in objects if o["kind"] == "Deployment" and wanted(o)]
    tmpl = cast("dict[str, object]", cast("dict[str, object]", dep["spec"])["template"])
    pod = cast("dict[str, object]", tmpl["spec"])
    containers = cast("list[dict[str, object]]", pod["containers"])
    (main,) = [c for c in containers if c["name"] == NS]
    svc_meta = cast("dict[str, object]", svc["metadata"])
    if (
        svc_meta.get("annotations")
        or svc["spec"]
        != {
            "type": "ClusterIP",
            "selector": SELECTOR,
            "ports": [{"name": "http", "port": PORT, "targetPort": TARGET}],
        }
        or cast("dict[str, object]", dep["spec"])["selector"] != {"matchLabels": SELECTOR}
        or not SELECTOR.items()
        <= cast("dict[str, object]", cast("dict[str, object]", tmpl["metadata"])["labels"]).items()
        or pod.get("hostNetwork")
        or {c["name"] for c in containers} != {NS, "telegram-path"}
        or main["ports"] != [{"name": "http", "containerPort": TARGET}]
        or main["command"] != ["python", "-m", "socrat_bot"]
    ):
        msg = "bot backend drift"
        raise ValueError(msg)
    routers: dict[str, object] = {}
    for p, kind in PATHS:
        matcher = "Path" if kind == "Exact" else "PathPrefix"
        routers["bot-" + (p.strip("/").replace("/", "-") or "root")] = {
            "rule": f"Host(`{HOST}`) && {matcher}(`{p}`)",
            "priority": source_priority(HOST, p, kind, strict_prefix=False),
            "entryPoints": ["closed"],
            "service": "bot",
        }
    return {
        "http": {
            "routers": routers,
            "services": {
                "bot": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": f"http://socrat-bot.socrat-bot.svc.cluster.local:{PORT}"}
                        ],
                    }
                }
            },
        }
    }


if __name__ == "__main__":
    print(yaml.safe_dump(fixture(render(), yaml.safe_load(CATALOG.read_text()), strict=False)))
