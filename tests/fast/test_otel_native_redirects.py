"""Exercise the real opener of each standalone DNS check without opening a socket."""

import io
import runpy
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "script",
    [
        "logging-coverage",
        "otel-log-delivery-matrix",
        "otel-application-http-smoke",
        "otel-application-trace-verify",
    ],
)
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_first_redirect_stops_native_client(script, status, tmp_path, monkeypatch):
    """Even a valid-looking Location must not receive another request."""
    module = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / f"{script}.py"))
    seen = []

    def respond(handler, req):
        seen.append(req.full_url)
        assert len(seen) == 1
        headers = Message()
        headers["Location"] = "https://other.invalid/new"
        reply = urllib.response.addinfourl(io.BytesIO(), headers, req.full_url, status)
        reply.msg = "Redirect"
        return reply

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", respond)
    monkeypatch.setattr(module["ssl"], "create_default_context", Mock())
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("os.umask", lambda mask: None)
    with pytest.raises(urllib.error.HTTPError) as error:
        if script == "logging-coverage":
            module["fetch"](module["LOKI"], Mock(), '{host_name!=""}', 600)
        elif script == "otel-application-trace-verify":
            module["fetch_trace"]("a" * 32)
        else:
            module["run"](tmp_path / "report")
    assert error.value.code == status
    assert len(seen) == 1
