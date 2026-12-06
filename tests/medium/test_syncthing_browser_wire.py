from urllib.parse import urlencode

from ci.quality.syncthing_browser_wire import HOST, REST_PATHS, valid_login


def test_exact_oidc_admission():
    query = dict(
        client_id="socrat-syncthing",
        response_type="code",
        redirect_uri=f"https://{HOST}/oauth2/callback",
        code_challenge_method="S256",
        scope="openid profile groups",
        state="synthetic",
        code_challenge="a" * 43,
    )
    base = "https://auth.socrat.alchemmist.xyz/application/o/authorize/?"
    assert valid_login(base + urlencode(query))
    for key in query:
        assert not valid_login(base + urlencode({**query, key: ""}))
    assert not valid_login(base.replace("auth.", "other.") + urlencode(query))
    assert not valid_login(
        base + urlencode(query) + "&redirect_uri=https://example.invalid/"
    )


def test_catalog_witness_requires_reviewed_denial(monkeypatch):
    from subprocess import CompletedProcess

    from ci.quality import public_advertised_routes as witness

    for data, matched in [
        (b"{}\n401 application/json\n", True),
        (b"{}\n200 application/json\n", False),
        (b"private\n401 application/json\n", False),
        (b"{}\n401 application/json\n/login", False),
    ]:
        monkeypatch.setattr(
            witness.subprocess,
            "run",
            lambda *a, **k: CompletedProcess([], 0, data, b""),
        )
        for path in REST_PATHS:
            assert (witness.probe_path(HOST, "192.0.2.1", path) == "matched") == matched


def test_gui_deep_link_cannot_pass_as_rest_denial(monkeypatch):
    from subprocess import CompletedProcess

    from ci.quality import public_advertised_routes as witness

    assert "/sync/" in witness.ADDITIONAL[HOST]
    for frame in (
        b"{}\n401 application/json\n",
        b"\n302 text/html\nhttp://sync.socrat.alchemmist.xyz:8080/sync/",
    ):
        monkeypatch.setattr(
            witness.subprocess,
            "run",
            lambda *a, **k: CompletedProcess([], 0, frame, b""),
        )
        assert witness.probe_path(HOST, "192.0.2.1", "/sync/") != "matched"
