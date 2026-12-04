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
