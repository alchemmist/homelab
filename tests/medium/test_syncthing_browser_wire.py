"""Tests for the syncthing browser OIDC wire and catalog witness contracts."""

from subprocess import CompletedProcess
from typing import Protocol
from urllib.parse import urlencode

import pytest

from ci.quality import public_advertised_routes as witness
from ci.quality.syncthing_browser_wire import HOST, REST_PATHS, valid_login


class RecordedRun(Protocol):
    """Shape of the subprocess.run stand-in recorded for one witness frame."""

    def __call__(self, *args: object, **kwargs: object) -> CompletedProcess[bytes]: ...


def captured_run(data: bytes) -> RecordedRun:
    """Stub subprocess.run with one recorded witness frame for a probe."""

    def fake(*args: object, **kwargs: object) -> CompletedProcess[bytes]:
        """Discard the audited argv/frame arguments and return the fixture.

        Only the captured frame affects the witness verdict.
        """
        del args, kwargs
        return CompletedProcess([], 0, data, b"")

    return fake


def test_exact_oidc_admission() -> None:
    """Only the exact reviewed OIDC query shape is admitted by the gate."""
    query: dict[str, str] = {
        "client_id": "socrat-syncthing",
        "response_type": "code",
        "redirect_uri": f"https://{HOST}/oauth2/callback",
        "code_challenge_method": "S256",
        "scope": "openid profile groups",
        "state": "synthetic",
        "code_challenge": "a" * 43,
    }
    base = "https://auth.socrat.alchemmist.xyz/application/o/authorize/?"
    assert valid_login(base + urlencode(query))
    for key in query:
        assert not valid_login(base + urlencode({**query, key: ""}))
    assert not valid_login(base.replace("auth.", "other.") + urlencode(query))
    assert not valid_login(base + urlencode(query) + "&redirect_uri=https://example.invalid/")


def test_catalog_witness_requires_reviewed_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    """The catalog witness only matches the reviewed REST denial frame."""
    for data, matched in [
        (b"{}\n401 application/json\n", True),
        (b"{}\n200 application/json\n", False),
        (b"private\n401 application/json\n", False),
        (b"{}\n401 application/json\n/login", False),
    ]:
        monkeypatch.setattr(witness.subprocess, "run", captured_run(data))
        for path in REST_PATHS:
            assert (witness.probe_path(HOST, "192.0.2.1", path) == "matched") == matched


def test_gui_deep_link_cannot_pass_as_rest_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    """A redirect to the GUI deep link never passes the REST denial witness."""
    assert "/sync/" in witness.ADDITIONAL[HOST]
    for frame in (
        b"{}\n401 application/json\n",
        b"\n302 text/html\nhttp://sync.socrat.alchemmist.xyz:8080/sync/",
    ):
        monkeypatch.setattr(witness.subprocess, "run", captured_run(frame))
        assert witness.probe_path(HOST, "192.0.2.1", "/sync/") != "matched"
