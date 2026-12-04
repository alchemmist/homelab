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
