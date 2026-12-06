"""The new browser name can only publish the dedicated OIDC gateway."""

import subprocess

import yaml

from ci.quality.public_web_catalog import ROOT


def render(*overrides: str) -> subprocess.CompletedProcess[str]:
    """Render the syncthing chart with optional helm override flags."""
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


def test_single_publication() -> None:
    """The browser name publishes only through the dedicated OIDC gateway."""
    result = render("--set", "browserOIDC.publish=true")
    assert result.returncode == 0, result.stderr
    documents = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    assert not any(
        doc["kind"] == "Certificate" and doc["metadata"]["name"] == "syncthing-private-ui-tls"
        for doc in documents
    )
    assert any(
        doc["kind"] == "Service" and doc["metadata"]["name"] == "public-web-syncthing-0"
        for doc in documents
    )
    hosts = {
        rule["host"]: (rule, doc["spec"]["tls"])
        for doc in yaml.safe_load_all(result.stdout)
        if doc and doc["kind"] == "Ingress"
        for rule in doc["spec"]["rules"]
    }
    host = "sync.socrat.alchemmist.xyz"
    assert set(hosts) == {host}
    rule, tls = hosts[host]
    assert tls == [{"hosts": [host], "secretName": "public-web-syncthing-browser-oidc-tls"}]
    assert rule["http"]["paths"] == [
        {
            "path": "/",
            "pathType": "Prefix",
            "backend": {"service": {"name": "syncthing-browser-oidc", "port": {"number": 80}}},
        }
    ]


def test_cannot_publish_without_gateway() -> None:
    """Publishing the browser name without its gateway is refused by the chart."""
    result = render("--set", "browserOIDC.publish=true,browserOIDC.enabled=false")
    assert result.returncode != 0
    assert "requires its OIDC gateway" in result.stderr


def test_gui_credential_is_local_to_authenticated_gateway() -> None:
    """The GUI credential stays local to the authenticated gateway."""
    result = render()
    assert result.returncode == 0
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    gateway = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == "syncthing-browser-oidc"
    )
    spec = gateway["spec"]["template"]["spec"]
    proxy, bridge = spec["containers"]
    assert "--allowed-group=syncthing-web-admins" in proxy["args"]
    assert "--upstream=http://127.0.0.1:14180/" in proxy["args"]
    assert not proxy.get("volumeMounts")
    assert not bridge.get("ports")
    assert sum("syncthing-oidc-upstream" in str(doc) for doc in docs) == 1
    cfg = next(d for d in docs if d["metadata"]["name"] == "syncthing-oidc-bridge")["data"][
        "nginx.conf"
    ]
    assert [line.strip() for line in cfg.splitlines() if "listen " in line] == [
        "listen 127.0.0.1:14180;"
    ]
    assert "include /run/gui-auth/header.conf;" in cfg


def test_reject_substituted_gui_backend() -> None:
    """A substituted direct browser route to the GUI backend is refused."""
    result = render(
        "--set-json",
        'publicEntry.routes=[{"name":"bad","host":"sync.socrat.alchemmist.xyz",'
        '"namespace":"syncthing","service":"public-web-syncthing-0","port":80,'
        '"authorization":"oidc"}]',
    )
    assert result.returncode != 0
    assert "Unreviewed direct browser route" in result.stderr
