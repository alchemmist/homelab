"""Render and verify password-self-service's narrowly scoped network contract."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _render(*args: str) -> list[dict]:
    result = subprocess.run(
        [
            "helm",
            "template",
            "password-self-service",
            "charts/password-self-service",
            "--namespace",
            "identity",
            *args,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def _ports(rules: list[dict]) -> set[tuple[str, int]]:
    return {
        (port["protocol"], port["port"]) for rule in rules for port in rule["ports"]
    }


def test_rendered_password_service_network_policy_is_minimal() -> None:
    documents = _render()
    policies = [doc for doc in documents if doc.get("kind") == "NetworkPolicy"]
    assert sorted(d["metadata"]["name"] for d in policies) == [
        "password-self-service",
        "password-self-service-nl-peer",
    ]
    (policy,) = [
        d for d in policies if d["metadata"]["name"] == "password-self-service"
    ]
    assert policy["metadata"]["namespace"] == "identity"
    assert policy["spec"]["podSelector"]["matchLabels"] == {
        "app": "password-self-service"
    }
    spec = policy["spec"]
    assert set(spec["policyTypes"]) == {"Ingress", "Egress"}

    ingress = spec["ingress"]
    assert len(ingress) == 1
    assert len(ingress[0]["from"]) == 1
    traefik_peer = ingress[0]["from"][0]
    assert traefik_peer["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "kube-system"
    }
    assert traefik_peer["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "traefik"
    }
    assert _ports(ingress) == {("TCP", 8080)}

    egress = spec["egress"]
    assert len(egress) == 2
    authentik, dns = egress
    assert authentik["to"][0]["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "identity"
    }
    assert authentik["to"][0]["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "authentik",
        "app.kubernetes.io/instance": "authentik",
        "app.kubernetes.io/component": "server",
    }
    assert len(authentik["to"]) == 1
    assert _ports([authentik]) == {("TCP", 9000)}
    assert dns["to"][0]["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "kube-system"
    }
    assert dns["to"][0]["podSelector"]["matchLabels"] == {"k8s-app": "kube-dns"}
    assert _ports([dns]) == {("UDP", 53), ("TCP", 53)}

    # No wildcard peer/range rule can silently grant unrelated callers or destinations.
    assert all("ipBlock" not in str(rule) for rule in ingress + egress)
    assert all(
        "namespaceSelector" in str(rule) and "podSelector" in str(rule)
        for rule in ingress + egress
    )

    service = next(doc for doc in documents if doc.get("kind") == "Service")
    assert service["spec"]["selector"] == spec["podSelector"]["matchLabels"]
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    assert (
        deployment["spec"]["template"]["metadata"]["labels"]
        == spec["podSelector"]["matchLabels"]
    )

    nginx = (ROOT / "charts/password-self-service/files/nginx.conf").read_text()
    assert "authentik-server.identity.svc.cluster.local" in nginx
    assert "proxy_pass http://authentik-server.identity.svc.cluster.local/" in nginx
    assert "listen 8080;" in nginx


def test_rehearsal_admission_changes_only_the_controller_peer() -> None:
    baseline = _render()
    enabled = _render("--set", "allowPublicEntryPeer=true")
    assert baseline != enabled
    (policy,) = [
        doc
        for doc in enabled
        if doc["kind"] == "NetworkPolicy"
        and doc["metadata"]["name"] == "password-self-service"
    ]
    (rule,) = policy["spec"]["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8080}]
    assert len(rule["from"]) == 2
    assert rule["from"].pop() == {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "public-entry"}
        },
        "podSelector": {
            "matchLabels": {"homelab.alchemmist.xyz/public-entry-controller": "true"}
        },
    }
    assert enabled == baseline


@pytest.mark.parametrize("value", ["true", "false", "1"])
def test_peer_flag_rejects_strings(value: str) -> None:
    with pytest.raises(subprocess.CalledProcessError) as exc:
        _render("--set-string", f"allowPublicEntryPeer={value}")
    assert "allowPublicEntryPeer" in exc.value.stderr


@pytest.mark.parametrize(
    "path,status,location,result",
    [
        (
            "/change-password/",
            302,
            "https://auth.socrat.alchemmist.xyz/change-password",
            "matched",
        ),
        (
            "/change-password/",
            302,
            "https://example.invalid/change-password",
            "unexpected-response",
        ),
        (
            "/change-password",
            302,
            "https://auth.socrat.alchemmist.xyz/if/flow/default-authentication-flow/?next=%2Fchange-password",
            "matched",
        ),
        (
            "/change-password",
            302,
            "https://auth.socrat.alchemmist.xyz/change-password",
            "unexpected-response",
        ),
        ("/change-password", 200, "", "unexpected-response"),
        ("/change-password/", 502, "", "http-502"),
        ("/change-password/", 502, "\nextra", "unexpected-response"),
    ],
)
def test_anonymous_password_path_witness(monkeypatch, path, status, location, result):
    from types import SimpleNamespace

    from ci.quality import password_route_probe as probe

    def run(args, *, capture_output, timeout):
        assert capture_output is True and timeout == 9
        assert (
            args[-1] == "https://" + probe.HOST + path
            and args[args.index("--proto") + 1] == "=https"
            and args[args.index("--resolve") + 1] == probe.HOST + ":443:192.0.2.1"
            and not {"--location", "--insecure", "--cookie"} & set(args)
        )
        return subprocess.CompletedProcess(
            args, 0, stdout=f"{status}\n{location}".encode()
        )

    monkeypatch.setattr(
        probe,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert probe.sample(path, ip="192.0.2.1") == result


@pytest.mark.parametrize(
    "last", [{}, {"publicIP": "::1"}, {"publicIP": "192.0.2.1"}, {"publicIP": 123}]
)
def test_password_probe_rejects_whole_invalid_inventory_before_network(
    tmp_path, monkeypatch, capsys, last
):
    from ci.quality import password_route_probe as probe

    catalog = tmp_path / "sites.yaml"
    catalog.write_text(
        yaml.safe_dump(
            {
                "replicas": {
                    "home": {"publicIP": "192.0.2.1"},
                    "nl": {"publicIP": "192.0.2.2"},
                    "moscow": last,
                }
            }
        )
    )
    monkeypatch.setattr(probe, "CATALOG", catalog)
    monkeypatch.setattr(
        probe, "sample", lambda *a, **kw: pytest.fail("unexpected network request")
    )
    assert probe.main() == 1
    assert "invalid-entrance-inventory" in capsys.readouterr().out


def test_password_loopback_control_uses_only_plain_http_on_local_forward(monkeypatch):
    from types import SimpleNamespace

    from ci.quality import password_route_probe as probe

    def run(args, *, capture_output, timeout):
        assert capture_output is True and timeout == 9
        assert args[-1] == "http://127.0.0.1:29864/change-password/"
        assert args[args.index("--proto") + 1] == "=http"
        assert args[args.index("--header") + 1] == "Host: " + probe.HOST
        assert "--resolve" not in args and "--location" not in args
        return subprocess.CompletedProcess(
            args, 0, stdout=b"302\n" + probe.EXPECTED[probe.ROOT + "/"].encode()
        )

    monkeypatch.setattr(
        probe,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert probe.sample(probe.ROOT + "/", local_port=29864) == "matched"
    with pytest.raises(ValueError):
        probe.sample(probe.ROOT + "/", local_port=29864, ip="192.0.2.1")


def test_password_probe_runs_real_curl_against_loopback_only():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from ci.quality import password_route_probe as probe

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Host")))
            if self.path not in probe.EXPECTED:
                self.send_error(404)
                return
            self.send_response(302)
            self.send_header("Location", probe.EXPECTED[self.path])
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path in probe.PATHS:
                assert probe.sample(path, local_port=server.server_port) == "matched"
        finally:
            server.shutdown()
            thread.join(3)
    assert seen == [
        ("/change-password/", "auth.socrat.alchemmist.xyz"),
        ("/change-password", "auth.socrat.alchemmist.xyz"),
    ]


@pytest.mark.parametrize(
    "path", ["/change-password?next=/", "/change-password/?next=/"]
)
def test_password_probe_rejects_query_before_transport(monkeypatch, path):
    from types import SimpleNamespace

    from ci.quality import password_route_probe as probe

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected transport for unreviewed query")

    monkeypatch.setattr(probe, "subprocess", SimpleNamespace(run=forbidden))
    with pytest.raises(ValueError, match="invalid probe target"):
        probe.sample(path, ip="192.0.2.1")


def test_release_only_enables_the_exact_nl_host_source_to_the_http_port():
    app = yaml.safe_load(
        (ROOT / "deploy/argocd/apps/password-self-service.yaml").read_text()
    )["spec"]
    helm = app["source"]["helm"]
    assert helm == {
        "releaseName": "password-self-service",
        "parameters": [{"name": "allowNlFlannelPeer", "value": "true"}],
    }
    (param,) = helm["parameters"]
    enabled = _render("--set", param["name"] + "=" + param["value"])
    (policy,) = [
        d
        for d in enabled
        if d["kind"] == "NetworkPolicy"
        and d["metadata"]["name"] == "password-self-service-nl-peer"
    ]
    assert policy["metadata"]["namespace"] == "identity"
    assert policy["spec"] == {
        "podSelector": {"matchLabels": {"app": "password-self-service"}},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [{"ipBlock": {"cidr": "10.42.0.0/32"}}],
                "ports": [{"protocol": "TCP", "port": 8080}],
            }
        ],
    }
    policy["spec"]["ingress"] = []
    assert enabled == _render()
    with pytest.raises(subprocess.CalledProcessError):
        _render("--set-string", "allowNlFlannelPeer=false")
