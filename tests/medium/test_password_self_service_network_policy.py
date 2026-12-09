"""Render and verify password-self-service's narrowly scoped network contract."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_EGRESS_RULES = 2
EXPECTED_INGRESS_SOURCES = 2
PROBE_TIMEOUT_SECONDS = 9


def _render(*args: str) -> list[dict[str, object]]:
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
    return cast(
        "list[dict[str, object]]", [item for item in yaml.safe_load_all(result.stdout) if item]
    )


def _meta(doc: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", doc["metadata"])


def _spec(doc: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", doc["spec"])


def _rules(doc: dict[str, object], direction: str) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", _spec(doc)[direction])


def _pairs(holder: dict[str, object], key: str) -> dict[str, object]:
    return cast("dict[str, object]", cast("dict[str, object]", holder[key])["matchLabels"])


def _ports(rules: list[dict[str, object]]) -> set[tuple[object, object]]:
    pairs: set[tuple[object, object]] = set()
    for rule in rules:
        for port in cast("list[dict[str, object]]", rule["ports"]):
            pairs.add((port["protocol"], port["port"]))
    return pairs


def test_rendered_password_service_network_policy_is_minimal() -> None:
    """Require the rendered password service NetworkPolicy to stay minimal.

    No wildcard peer/range rule can silently grant
    unrelated callers or destinations.
    """
    documents = _render()
    policies = [doc for doc in documents if doc.get("kind") == "NetworkPolicy"]
    assert sorted(cast("str", _meta(d)["name"]) for d in policies) == [
        "password-self-service",
        "password-self-service-nl-peer",
    ]
    (policy,) = [d for d in policies if _meta(d)["name"] == "password-self-service"]
    assert _meta(policy)["namespace"] == "identity"
    assert _pairs(_spec(policy), "podSelector") == {"app": "password-self-service"}
    spec = _spec(policy)
    assert set(cast("list[str]", spec["policyTypes"])) == {"Ingress", "Egress"}
    pod_match_labels = _pairs(spec, "podSelector")

    ingress = _rules(policy, "ingress")
    assert len(ingress) == 1
    first_sources = cast("list[dict[str, object]]", ingress[0]["from"])
    assert len(first_sources) == 1
    traefik_peer = first_sources[0]
    assert _pairs(traefik_peer, "namespaceSelector") == {
        "kubernetes.io/metadata.name": "kube-system"
    }
    assert _pairs(traefik_peer, "podSelector") == {"app.kubernetes.io/name": "traefik"}
    assert _ports(ingress) == {("TCP", 8080)}

    egress = _rules(policy, "egress")
    assert len(egress) == EXPECTED_EGRESS_RULES
    authentik, dns = egress
    authentik_targets = cast("list[dict[str, object]]", authentik["to"])
    assert len(authentik_targets) == 1
    assert _pairs(authentik_targets[0], "namespaceSelector") == {
        "kubernetes.io/metadata.name": "identity"
    }
    assert _pairs(authentik_targets[0], "podSelector") == {
        "app.kubernetes.io/name": "authentik",
        "app.kubernetes.io/instance": "authentik",
        "app.kubernetes.io/component": "server",
    }
    assert _ports([authentik]) == {("TCP", 9000)}
    dns_targets = cast("list[dict[str, object]]", dns["to"])
    assert _pairs(dns_targets[0], "namespaceSelector") == {
        "kubernetes.io/metadata.name": "kube-system"
    }
    assert _pairs(dns_targets[0], "podSelector") == {"k8s-app": "kube-dns"}
    assert _ports([dns]) == {("UDP", 53), ("TCP", 53)}

    assert all("ipBlock" not in str(rule) for rule in ingress + egress)
    assert all("namespaceSelector" in str(rule) for rule in ingress + egress)
    assert all("podSelector" in str(rule) for rule in ingress + egress)

    service = next(doc for doc in documents if doc.get("kind") == "Service")
    assert cast("dict[str, object]", _spec(service)["selector"]) == pod_match_labels
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    deployment_spec = cast("dict[str, object]", _spec(deployment)["template"])
    deployment_meta = cast("dict[str, object]", deployment_spec["metadata"])
    assert cast("dict[str, object]", deployment_meta["labels"]) == pod_match_labels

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
        if doc["kind"] == "NetworkPolicy" and _meta(doc)["name"] == "password-self-service"
    ]
    (rule,) = _rules(policy, "ingress")
    assert rule["ports"] == [{"protocol": "TCP", "port": 8080}]
    rule_sources = cast("list[dict[str, object]]", rule["from"])
    assert len(rule_sources) == EXPECTED_INGRESS_SOURCES
    assert rule_sources.pop() == {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "public-entry"}},
        "podSelector": {"matchLabels": {"homelab.alchemmist.xyz/public-entry-controller": "true"}},
    }
    assert enabled == baseline


@pytest.mark.parametrize("value", ["true", "false", "1"])
def test_peer_flag_rejects_strings(value: str) -> None:
    with pytest.raises(subprocess.CalledProcessError) as exc:
        _render("--set-string", f"allowPublicEntryPeer={value}")
    assert "allowPublicEntryPeer" in exc.value.stderr


@pytest.mark.parametrize(
    ("path", "status", "location", "result"),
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
def test_anonymous_password_path_witness(
    monkeypatch: pytest.MonkeyPatch, path: str, status: int, location: str, result: str
) -> None:
    from ci.quality import password_route_probe as probe

    def run(argv: list[str], *, allowed: range, timeout: int) -> subprocess.CompletedProcess[str]:
        """Assert the reviewed dispatcher's probe invocation contract.

        The dispatcher must accept non-zero curl exits so the
        probe can classify them as transfer-unverified instead
        of crashing.
        """
        assert timeout == PROBE_TIMEOUT_SECONDS
        assert 0 in allowed
        assert 1 in allowed
        assert argv[-1] == "https://" + probe.HOST + path
        assert argv[argv.index("--proto") + 1] == "=https"
        assert argv[argv.index("--resolve") + 1] == probe.HOST + ":443:192.0.2.1"
        assert not {"--location", "--insecure", "--cookie"} & set(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=f"{status}\n{location}")

    monkeypatch.setattr(probe, "command", run)
    assert probe.sample(path, ip="192.0.2.1") == result


@pytest.mark.parametrize(
    "last", [{}, {"publicIP": "::1"}, {"publicIP": "192.0.2.1"}, {"publicIP": 123}]
)
def test_password_probe_rejects_whole_invalid_inventory_before_network(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    last: dict[str, object],
) -> None:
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
        probe, "sample", lambda *_args, **_kw: pytest.fail("unexpected network request")
    )
    assert probe.main() == 1
    assert "invalid-entrance-inventory" in capsys.readouterr().out


def test_password_loopback_control_uses_only_plain_http_on_local_forward(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ci.quality import password_route_probe as probe

    def run(argv: list[str], *, allowed: range, timeout: int) -> subprocess.CompletedProcess[str]:
        assert timeout == PROBE_TIMEOUT_SECONDS
        assert 0 in allowed
        assert argv[-1] == "http://127.0.0.1:29864/change-password/"
        assert argv[argv.index("--proto") + 1] == "=http"
        assert argv[argv.index("--header") + 1] == "Host: " + probe.HOST
        assert "--resolve" not in argv
        assert "--location" not in argv
        return subprocess.CompletedProcess(
            argv, 0, stdout="302\n" + probe.EXPECTED[probe.ROOT + "/"]
        )

    monkeypatch.setattr(probe, "command", run)
    assert probe.sample(probe.ROOT + "/", local_port=29864) == "matched"
    with pytest.raises(ValueError, match="invalid probe target"):
        probe.sample(probe.ROOT + "/", local_port=29864, ip="192.0.2.1")


def test_password_probe_runs_real_curl_against_loopback_only() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from typing import override

    from ci.quality import password_route_probe as probe

    seen: list[tuple[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append((self.path, self.headers.get("Host")))
            if self.path not in probe.EXPECTED:
                self.send_error(404)
                return
            self.send_response(302)
            self.send_header("Location", probe.EXPECTED[self.path])
            self.end_headers()

        @override
        def log_message(self, *_args: object) -> None:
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


@pytest.mark.parametrize("path", ["/change-password?next=/", "/change-password/?next=/"])
def test_password_probe_rejects_query_before_transport(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from ci.quality import password_route_probe as probe

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("unexpected transport for unreviewed query")

    monkeypatch.setattr(probe, "command", forbidden)
    with pytest.raises(ValueError, match="invalid probe target"):
        probe.sample(path, ip="192.0.2.1")


def test_release_only_enables_the_exact_nl_host_source_to_the_http_port() -> None:
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/password-self-service.yaml").read_text())[
        "spec"
    ]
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
        if d["kind"] == "NetworkPolicy" and _meta(d)["name"] == "password-self-service-nl-peer"
    ]
    assert _meta(policy)["namespace"] == "identity"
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
    _rules(policy, "ingress").clear()
    assert enabled == _render()
    with pytest.raises(subprocess.CalledProcessError):
        _render("--set-string", "allowNlFlannelPeer=false")
