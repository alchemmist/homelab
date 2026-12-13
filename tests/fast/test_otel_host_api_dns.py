"""Verify native refresher routing without production credentials or network calls."""

import hashlib
import io
import json
import runpy
import ssl
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "ansible/scripts/otel-host-credentials.py"
CLIENT = runpy.run_path(str(SOURCE))
DNS = "https://api.socrat.alchemmist.xyz:16443"
LEGACY = "https://10.250.0.1:6443"
RESOURCE = "/api/v1/namespaces/example/serviceaccounts/fixture/token"


class Body(io.BytesIO):
    """Mock only the transport response, not the opener's policy."""

    msg: object = None


@pytest.mark.parametrize("origin", [LEGACY, DNS])
@pytest.mark.parametrize("status", [200, 301, 302, 303, 307, 308, 403])
def test_exact_origin(monkeypatch: pytest.MonkeyPatch, origin: str, status: int) -> None:
    """No proxy, redirect, alternate destination or replay, including POST-to-GET."""
    seen = []

    def respond(handler: urllib.request.HTTPSHandler, req: urllib.request.Request) -> object:
        seen.append(req.full_url)
        assert seen == [origin + RESOURCE]
        assert not req.has_proxy()
        assert req.host == origin.removeprefix("https://")
        assert req.get_header("Authorization") == "Bearer synthetic"
        assert req.get_method() == "POST"
        headers = Message()
        headers["Location"] = "https://other.invalid/new"
        return urllib.response.addinfourl(Body(b"{}"), headers, req.full_url, status)

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", respond)
    monkeypatch.setattr(
        urllib.request, "getproxies", lambda: pytest.fail("environment proxy lookup")
    )

    def request() -> object:
        return CLIENT["api"](
            {"apiServer": origin},
            {"token": "synthetic"},
            ssl.create_default_context(),
            RESOURCE,
            {"kind": "TokenRequest"},
        )

    if status == 200:
        assert request() == {}
    else:
        with pytest.raises(urllib.error.HTTPError) as error:
            request()
        assert error.value.code == status
        error.value.close()
    assert seen == [origin + RESOURCE]


@pytest.mark.parametrize(
    "origin",
    [
        DNS + "/",
        DNS + "@other.invalid",
        DNS.replace("https:", "http:"),
        DNS.replace("16443", "6443"),
        None,
    ],
)
def test_refuse_before_token_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: object
) -> None:
    """No token file exists: bad routes must be rejected before attempting to open it."""
    (tmp_path / "credentials.json").write_text(json.dumps({"apiServer": origin}))
    monkeypatch.setitem(CLIENT["run"].__globals__, "ROOT", tmp_path)
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("os.umask", lambda _: None)
    with pytest.raises(ValueError, match="Unreviewed Kubernetes API origin"):
        CLIENT["run"]()


def test_guarded_play_pins_updated_source() -> None:
    """The maintenance path must still check the reviewed source hash."""
    play = (ROOT / "ansible/playbooks/otel-production-credentials.yml").read_text()
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert f"rstrip=false) | hash('sha256') ==\n                '{digest}'" in play


def test_dns_unavailable_never_retries_old_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unavailable name must not trigger an implicit IP fallback."""
    seen = []

    def unavailable(_handler: urllib.request.HTTPSHandler, req: urllib.request.Request) -> None:
        seen.append(req.full_url)
        raise urllib.error.URLError("fixture lookup failure")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", unavailable)
    with pytest.raises(urllib.error.URLError):
        CLIENT["api"](
            {"apiServer": DNS}, {"token": "synthetic"}, ssl.create_default_context(), RESOURCE
        )
    assert seen == [DNS + RESOURCE]
