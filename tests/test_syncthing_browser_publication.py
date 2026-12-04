"""The new browser name can only publish the dedicated OIDC gateway."""

import subprocess

import yaml

from ci.quality.public_web_catalog import ROOT


def render(*overrides):
    return subprocess.run(
        [
            "helm",
            "template",
            "syncthing",
            str(ROOT / "charts/syncthing"),
            "-n",
            "syncthing",
            *overrides,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_additive_publication():
    result = render("--set", "browserOIDC.publish=true")
    assert result.returncode == 0, result.stderr
    hosts = {
        rule["host"]: (rule, doc["spec"]["tls"])
        for doc in yaml.safe_load_all(result.stdout)
        if doc and doc["kind"] == "Ingress"
        for rule in doc["spec"]["rules"]
    }
    host = "sync.socrat.alchemmist.xyz"
    assert set(hosts) == {host, "0.socrat.alchemmist.xyz", "1.socrat.alchemmist.xyz"}
    rule, tls = hosts[host]
    assert tls == [
        {"hosts": [host], "secretName": "public-web-syncthing-browser-oidc-tls"}
    ]
    assert rule["http"]["paths"] == [
        {
            "path": "/",
            "pathType": "Prefix",
            "backend": {
                "service": {"name": "syncthing-browser-oidc", "port": {"number": 80}}
            },
        }
    ]


def test_cannot_publish_without_gateway():
    result = render("--set", "browserOIDC.publish=true,browserOIDC.enabled=false")
    assert result.returncode != 0 and "requires its OIDC gateway" in result.stderr


def test_gui_credential_is_local_to_authenticated_gateway():
    result = render()
    assert result.returncode == 0
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    gateway = next(
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"]["name"] == "syncthing-browser-oidc"
    )
    spec = gateway["spec"]["template"]["spec"]
    proxy, bridge = spec["containers"]
    assert "--allowed-group=syncthing-web-admins" in proxy["args"]
    assert "--upstream=http://127.0.0.1:14180/" in proxy["args"]
    assert not proxy.get("volumeMounts") and not bridge.get("ports")
    assert sum("syncthing-oidc-upstream" in str(doc) for doc in docs) == 1
    cfg = next(d for d in docs if d["metadata"]["name"] == "syncthing-oidc-bridge")[
        "data"
    ]["nginx.conf"]
    assert [line.strip() for line in cfg.splitlines() if "listen " in line] == [
        "listen 127.0.0.1:14180;"
    ]
    assert "include /run/gui-auth/header.conf;" in cfg
