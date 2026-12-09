"""Local-only HTTP/Helm checks; never calls live cluster or inference."""

import ast
import http.client
import http.server
import importlib.util
import subprocess
import threading
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import AsyncMock, MagicMock, Mock, patch

if TYPE_CHECKING:
    from unittest.mock import _patch_pass_arg

import yaml

ROOT = Path(__file__).resolve().parents[2]

OK_STATUS = 200
BAD_REQUEST_STATUS = 400
NOT_FOUND_STATUS = 404
PERMANENT_REDIRECT_STATUS = 308
CHALLENGE_REDIRECT_STATUS = 302
FORBIDDEN_STATUS = 403
METHOD_NOT_ALLOWED_STATUS = 405
UNAUTHORIZED_STATUS = 401
UNAVAILABLE_STATUS = 503
spec = importlib.util.spec_from_file_location(
    "queue_web", ROOT / "charts/spi-triage/ui/queue_web.py"
)
assert spec is not None
assert spec.loader is not None
web = importlib.util.module_from_spec(spec)
spec.loader.exec_module(web)
RealConnection = http.client.HTTPConnection


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered document value to its mapping."""
    return cast("dict[str, object]", value)


def _mappings(value: object) -> "list[dict[str, object]]":
    """Narrow one rendered document value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


RealAuthorization = web.Handler.authorization


class QueueWebTests(unittest.TestCase):
    """Exercise the SPI queue web handler against rendered assets."""

    auth_patch: "_patch_pass_arg[MagicMock | AsyncMock]"
    server: http.server.ThreadingHTTPServer
    thread: threading.Thread

    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.auth_patch = patch.object(web.Handler, "authorization", return_value=200)
        cls.auth_patch.start()
        cls.server = web.Server(("127.0.0.1", 0), web.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    @override
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)
        cls.auth_patch.stop()

    def request(
        self,
        method: str = "GET",
        path: str = "/queue/",
        body: "str | bytes | None" = None,
        extra: "dict[str, str] | None" = None,
    ) -> "tuple[int, dict[str, str], bytes]":
        headers = {
            "Host": "rustfs.socrat.alchemmist.xyz",
            "X-authentik-groups": "homelab-owner",
        }
        headers.update(extra or {})
        c = RealConnection("127.0.0.1", self.server.server_port, timeout=3)
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        result: tuple[int, dict[str, str], bytes] = (
            r.status,
            dict(cast("dict[str, str]", r.headers)),
            r.read(),
        )
        c.close()
        return result

    def test_static_csp_and_no_framework(self) -> None:
        code, headers, body = self.request()
        assert code == OK_STATUS
        assert "private, no-store" in headers["Cache-Control"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert "script-src 'self'" in headers["Content-Security-Policy"]
        assert "'unsafe-inline'" not in headers["Content-Security-Policy"]
        assert b"https://" not in body
        js = (ROOT / "charts/spi-triage/ui/app.js").read_text()
        assert "innerHTML" not in js
        assert "textContent" in js
        assert "expected_updated" in js

    def test_host_group_and_arbitrary_path_denied(self) -> None:
        assert self.request(extra={"Host": "evil.invalid"})[0] == BAD_REQUEST_STATUS
        assert self.request(path="/queue/../../service.py")[0] == NOT_FOUND_STATUS
        assert self.request(path="/queue/app.js?x=1")[0] == NOT_FOUND_STATUS
        assert self.request(path="/queue")[0] == PERMANENT_REDIRECT_STATUS

    def test_anonymous_challenge_returns_exact_queue_and_does_not_trust_identity_header(
        self,
    ) -> None:
        with patch.object(web.Handler, "authorization", return_value=401):
            code, headers, _ = self.request(extra={"X-authentik-groups": "homelab-owner"})
        assert code == CHALLENGE_REDIRECT_STATUS
        assert web.urllib.parse.parse_qs(web.urllib.parse.urlsplit(headers["Location"]).query)[
            "rd"
        ] == [web.ORIGIN + "/queue/"]

    def test_csrf_rejected_before_upstream(self) -> None:
        for extra in (
            {},
            {"Origin": "https://evil.invalid", "X-SPI-Queue": "1"},
            {"Origin": web.ORIGIN, "X-SPI-Queue": "1", "Sec-Fetch-Site": "cross-site"},
        ):
            with patch.object(web.http.client, "HTTPConnection") as upstream:
                assert self.request("POST", "/queue/api/cancel", "{}", extra)[0] == FORBIDDEN_STATUS
                upstream.assert_not_called()

    def test_fixed_upstream_and_no_cookie_identity_or_worker_header_forwarding(self) -> None:
        response = Mock(status=200)
        response.read.return_value = b'{"items":[],"counts":{}}'
        connection = Mock()
        connection.getresponse.return_value = response
        headers = {
            "Origin": web.ORIGIN,
            "X-SPI-Queue": "1",
            "Content-Type": "application/json",
            "Cookie": "opaque-test",
            "X-Worker-Token": "must-not-forward",
        }
        with (
            patch.object(web, "TOKEN", "local-fixture-token"),
            patch.object(web.http.client, "HTTPConnection", return_value=connection) as factory,
        ):
            code, _, body = self.request("POST", "/queue/api/list", "{}", headers)
        assert code == OK_STATUS
        factory.assert_called_once_with("spi-triage.automation.svc.cluster.local", 8080, timeout=8)
        args, kwargs = connection.request.call_args
        assert args == ("POST", "/operator/queue/list")
        assert set(kwargs["headers"]) == {"Content-Type", "X-Queue-Token"}
        assert b"local-fixture-token" not in body
        connection.close.assert_called_once()

    def test_no_arbitrary_proxy_target_or_cors(self) -> None:
        headers = {
            "Origin": web.ORIGIN,
            "X-SPI-Queue": "1",
            "Content-Type": "application/json",
        }
        with patch.object(web.http.client, "HTTPConnection") as upstream:
            assert self.request("POST", "/queue/api/claim", "{}", headers)[0] == NOT_FOUND_STATUS
            upstream.assert_not_called()
        code, response_headers, _ = self.request("OPTIONS")
        assert code == METHOD_NOT_ALLOWED_STATUS
        assert "Access-Control-Allow-Origin" not in response_headers


class QueueAuthorizationTests(unittest.TestCase):
    """Verify callers authorize only with a real session cookie."""

    def test_caller_groups_never_authorize_without_real_cookie(self) -> None:
        from email.message import Message

        handler = Mock()
        handler.headers = Message()
        handler.headers["X-authentik-groups"] = "homelab-owner"
        with patch.object(web.AUTH, "open") as auth:
            assert RealAuthorization(handler) == UNAUTHORIZED_STATUS
            auth.assert_not_called()

    def test_only_trusted_auth_response_groups_grant_access(self) -> None:
        from email.message import Message

        handler = Mock()
        handler.headers = Message()
        handler.headers["Cookie"] = "opaque-local-session-fixture"
        handler.headers["X-authentik-groups"] = "homelab-owner"
        with patch.object(web.AUTH, "open") as auth:
            response = auth.return_value.__enter__.return_value
            response.status = 204
            response.headers = {"X-authentik-groups": "viewer"}
            assert RealAuthorization(handler) == FORBIDDEN_STATUS
            response.headers = {"X-authentik-groups": "homelab-owner"}
            assert RealAuthorization(handler) == OK_STATUS
            request = auth.call_args.args[0]
            assert request.full_url == web.ORIGIN + "/outpost.goauthentik.io/auth/nginx"
            assert request.get_header("Cookie") == "opaque-local-session-fixture"
        with patch.object(web.AUTH, "open", side_effect=OSError()):
            assert RealAuthorization(handler) == UNAVAILABLE_STATUS


class QueueHelmTests(unittest.TestCase):
    """Check the queue chart's private routes and identity.

    The cookie is verified directly at the same fixed TLS
    endpoint as Reader.
    """

    def test_private_routes_network_identity_and_separate_secret(self) -> None:
        raw = subprocess.check_output(
            [
                "helm",
                "template",
                "spi-triage",
                str(ROOT / "charts/spi-triage"),
                "-n",
                "automation",
                "-f",
                str(ROOT / "charts/spi-triage/values-off-live.yaml"),
            ]
        )
        docs = list(yaml.safe_load_all(raw))

        def get(kind: str, name: str) -> dict[str, object]:
            found = next(
                d for d in docs if d and d["kind"] == kind and d["metadata"]["name"] == name
            )
            return cast("dict[str, object]", found)

        ingress = get("Ingress", "spi-queue-ui")
        first_rule = _g(_mappings(_g(ingress["spec"])["rules"])[0])
        assert first_rule["host"] == "rustfs.socrat.alchemmist.xyz"
        assert "traefik.ingress.kubernetes.io/router.middlewares" not in _g(
            _g(ingress["metadata"])["annotations"]
        )
        tree = ast.parse((ROOT / "charts/spi-triage/ui/queue_web.py").read_text())
        assert "/outpost.goauthentik.io/auth/nginx" in {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        deployment = get("Deployment", "spi-queue-ui")
        pod = _g(_g(_g(deployment["spec"])["template"])["spec"])
        assert not pod["automountServiceAccountToken"]
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-3"}
        container = _mappings(pod["containers"])[0]
        assert "@sha256:4cd6a12" in cast("str", container["image"])
        assert "env" not in container
        trust_volume = _g(_mappings(pod["volumes"])[1])
        assert _g(trust_volume["secret"])["secretName"] == "spi-queue-control"
        control_mount = _g(_mappings(container["volumeMounts"])[1])
        assert control_mount["mountPath"] == "/queue-control"
        net = _g(get("NetworkPolicy", "spi-queue-ui")["spec"])
        net_ingress = _g(_mappings(net["ingress"])[0])
        net_source = _g(_mappings(_g(net_ingress["from"]))[0])
        selector = _g(_g(net_source["podSelector"])["matchLabels"])
        assert selector["app.kubernetes.io/name"] == "traefik"
        egress = _mappings(net["egress"])
        assert any(
            _g(target.get("podSelector", {})).get("matchLabels") == {"app": "spi-triage"}
            for rule in egress
            for target in _mappings(rule["to"])
        )
        cidrs = {
            cast("str", _g(target["ipBlock"])["cidr"])
            for rule in egress
            for target in _mappings(rule["to"])
            if "ipBlock" in target
        }
        assert cidrs == {"109.173.40.247/32", "109.120.141.60/32"}
        for rule in egress:
            if any("ipBlock" in target for target in _mappings(rule["to"])):
                assert rule["ports"] == [{"port": 443, "protocol": "TCP"}]


if __name__ == "__main__":
    unittest.main()
