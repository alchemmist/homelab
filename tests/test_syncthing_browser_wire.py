from urllib.parse import urlencode

from ci.quality.syncthing_browser_wire import HOST, valid_login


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
        for path in witness.ADDITIONAL[HOST]:
            assert (witness.probe_path(HOST, "192.0.2.1", path) == "matched") == matched
