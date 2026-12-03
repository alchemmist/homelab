import subprocess
from types import SimpleNamespace

import pytest

from ci.quality import public_advertised_routes as checks


@pytest.mark.parametrize(
    "path,reply,ok",
    [
        ("/ping", b"pong\n200 text/plain", True),
        ("/ping", b"pong\n200 text/html", False),
        ("/ping", b"pong\n\n200 text/plain", False),
        ("/api/v1/user", b"Unauthorized\n\n401 text/plain", True),
        ("/api/v1/user", b"Unauthorized\n401 text/plain", False),
        ("/api/v1/user", b"Unauthorized\n\n200 text/plain", False),
        ("/api/v1/user", b"\n401 text/plain", False),
        ("/web/embed.js", b"fixture\n200 text/javascript", True),
        ("/web/embed.js", b"drift\n200 text/javascript", False),
        ("/web/embed.js", b"fixture\n200 text/html", False),
    ],
)
def test_remark_public_response(monkeypatch, path, reply, ok):
    from hashlib import sha256
    from types import SimpleNamespace

    monkeypatch.setattr(checks, "REMARK_EMBED_SHA256", sha256(b"fixture").hexdigest())

    def run(args, **kwargs):
        assert args[-1] == "https://" + checks.REMARK + path
        return subprocess.CompletedProcess(args, 0, reply)

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert (checks._path(checks.REMARK, "192.0.2.1", path) == "matched") is ok


@pytest.mark.parametrize(
    "host,status,body,want",
    [
        (
            checks.BLOG,
            "200 text/html",
            b"<title>Personal blog of Anton Grishin</title>",
            "matched",
        ),
        (
            checks.MONORI,
            "401 application/json",
            b'{"detail":"Not authenticated"}',
            "matched",
        ),
        (
            checks.MONORI,
            "401 application/json",
            b'{"detail":"Missing bearer token"}',
            "unexpected-application-response",
        ),
        (
            checks.MONORI,
            "200 application/json",
            b"{}",
            "unexpected-application-response",
        ),
        (checks.BLOG, "200 text/html", b"wrong", "unexpected-application-response"),
        (
            checks.VENICE,
            "401 application/json",
            b'{"detail":"Missing bearer token"}',
            "matched",
        ),
        (
            checks.VENICE,
            "200 application/json",
            b"{}",
            "unexpected-application-response",
        ),
        (checks.VENICE, "401 text/html", b"<html/>", "unexpected-application-response"),
    ],
)
def test_fresh_anonymous_fixed_peer(monkeypatch, host, status, body, want):
    def run(args, **kwargs):
        assert (
            args[:4] == ["curl", "--disable", "--noproxy", "*"]
            and "-k" not in args
            and "--location" not in args
        )
        assert (
            args[args.index("--resolve") + 1] == host + ":443:192.0.2.1"
            and args[-1] == "https://" + host + checks.PATHS[host]
        )
        return subprocess.CompletedProcess(args, 0, body + b"\n" + status.encode(), b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert checks._path(host, "192.0.2.1", checks.PATHS[host]) == want


def test_no_dns_derived_connection_or_partial_acceptance():
    routes = {"192.0.2.1": "matched", "192.0.2.2": "tls-handshake-failed"}
    good = {"A": ["192.0.2.1"], "AAAA": []}
    bad = {"A": list(routes), "AAAA": []}
    assert checks.verdict(good, good, routes) == "advertised-paths-matched"
    assert checks.verdict(bad, bad, routes) == "advertised-path-not-verified"
    assert checks.verdict(bad, good, routes) == "dns-changed"
    for d in (
        {"A": None, "AAAA": []},
        {"A": [], "AAAA": []},
        {"A": ["192.0.2.1"], "AAAA": None},
        {"A": ["192.0.2.1"], "AAAA": ["::1"]},
        {"A": ["192.0.2.4"], "AAAA": []},
    ):
        assert checks.verdict(d, d, routes) != "advertised-paths-matched"


def test_legacy_home_only_dns_must_not_skip_direct_monori_checks(monkeypatch, capsys):
    import json

    import yaml

    ips = {v["publicIP"] for v in yaml.safe_load(checks.CATALOG.read_text())["replicas"].values()}
    called = []
    monkeypatch.setattr(checks, "check", lambda host, ip: called.append((host, ip)) or "matched")
    monkeypatch.setattr(
        checks,
        "observe",
        lambda site, ip, hosts: (
            site,
            {
                h + "/" + p: {"A": ["109.173.40.247"], "AAAA": []}
                for h in hosts
                for p in ("tcp", "udp")
            },
        ),
    )
    assert checks.main() == 1
    assert {ip for host, ip in called if host == checks.MONORI} == ips
    assert set(json.loads(capsys.readouterr().out)["https"][checks.MONORI]) == ips


@pytest.mark.parametrize(
    "body,expected",
    [
        (b'{"user":null,"writable":false,"bootstrap_required":false}', "matched"),
        (
            b'{"user":null,"writable":0,"bootstrap_required":false}',
            "unexpected-application-response",
        ),
        (
            b'{"writable":false,"bootstrap_required":false}',
            "unexpected-application-response",
        ),
        (
            b'{"user":null,"writable":true,"writable":false,"bootstrap_required":false}',
            "unexpected-application-response",
        ),
    ],
)
def test_wiki_anonymous_contract(monkeypatch, body, expected):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 0, body + b"\n200 application/json", b""),
    )
    assert checks.check(checks.WIKI, "192.0.2.1") == expected


@pytest.mark.parametrize("broken", [False, True])
def test_selfip_requires_all_direct_routes(monkeypatch, broken):
    monkeypatch.setattr(
        checks,
        "check",
        lambda host, ip: "tls-handshake-failed" if broken and host == checks.WIKI else "matched",
    )
    monkeypatch.setattr(
        checks,
        "observe",
        lambda site, ip, hosts: (
            site,
            {h + "/" + p: {"A": [ip], "AAAA": []} for h in hosts for p in ("tcp", "udp")},
        ),
    )
    assert checks.main() == int(broken)


@pytest.mark.parametrize("fault", [None, "same", "cross", "ambiguous", "missing", "unknown"])
def test_tls_domain_requires_positive_and_negative_controls(fault):
    from ci.quality.blog_tls_path import correlated

    rows = {
        "a": {"a": "resumed", "b": "full-handshake"},
        "b": {"a": "full-handshake", "b": "resumed"},
        "s": {"a": "resumed", "b": "full-handshake"},
    }
    if fault == "same":
        rows["a"]["a"] = "full-handshake"
    elif fault == "cross":
        rows["a"]["b"] = "resumed"
    elif fault == "ambiguous":
        rows["s"]["b"] = "resumed"
    elif fault == "missing":
        del rows["s"]["a"]
    elif fault == "unknown":
        rows["s"]["b"] = "unverified"
    assert correlated(rows, ["a", "b"], ["s"]) == ({} if fault else {"s": "a"})


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "wrong-realm",
        "registry-open",
        "slash-redirect",
        "ping-drift",
        "anonymous-list",
        "wrong-version",
    ],
)
def test_native_auth_and_slash_boundaries_on_same_peer(monkeypatch, fault):
    results = {
        "/v2/": b'{"errors":[{"code":"UNAUTHORIZED"}]}\n401 application/json\n' + checks.CHALLENGE,
        "/v2": b"<title>Harbor</title>\n200 text/html",
        "/api/v2.0/ping": b"Pong\n200 text/plain",
        "/api/version": b'{"Version":"v3.2.1+abc"}\n200 application/json',
        "/api/v1/applications": b'{"code":16,"error":"no session information","message":"no session information"}\n401 application/json',
    }
    cases = {
        "wrong-realm": (
            "/v2/",
            results["/v2/"].replace(b"harbor.socrat", b"other.socrat"),
        ),
        "registry-open": ("/v2/", results["/v2/"].replace(b"401", b"200")),
        "slash-redirect": ("/v2", b"\n301 text/html"),
        "ping-drift": ("/api/v2.0/ping", b"OK\n200 text/plain"),
        "anonymous-list": (
            "/api/v1/applications",
            results["/api/v1/applications"].replace(b"{", b'{"items":[],'),
        ),
        "wrong-version": (
            "/api/version",
            b'{"Version":"unknown"}\n200 application/json',
        ),
    }
    if fault:
        p, value = cases[fault]
        results[p] = value

    def run(args, **kw):
        from urllib.parse import urlsplit

        url = urlsplit(args[-1])
        assert args[args.index("--resolve") + 1] == url.hostname + ":443:192.0.2.1"
        assert ("%header{www-authenticate}" in args[-2]) == (url.path == "/v2/")
        assert "--location" not in args
        return subprocess.CompletedProcess(args, 0, results[url.path], b"")

    monkeypatch.setattr(subprocess, "run", run)
    h = checks.check(checks.HARBOR, "192.0.2.1")
    a = checks.check(checks.ARGO, "192.0.2.1")
    assert (h == "matched") == (
        fault not in ("wrong-realm", "registry-open", "slash-redirect", "ping-drift")
    )
    assert (a == "matched") == (fault not in ("anonymous-list", "wrong-version"))


@pytest.mark.parametrize(
    "change", ["none", "wrong-origin", "relative", "adjacent", "accepted-health"]
)
def test_bot_read_probe_never_follows_oauth_or_sends_a_webhook(monkeypatch, change):
    from ci.quality import socrat_bot_delivery as bot

    seen = []

    def run(args, **kw):
        assert (
            args[:4] == ["curl", "--disable", "--noproxy", "*"]
            and "--location" not in args
            and args[args.index("--resolve") + 1] == bot.HOST + ":443:192.0.2.1"
        )
        seen.append(args[-1])
        loc = {
            "wrong-origin": "https://auth.socrat.alchemmist.xyz.other.invalid/application/o/authorize/?fixture=1",
            "relative": "/application/o/authorize/?fixture=1",
            "adjacent": "https://auth.socrat.alchemmist.xyz/application/o/authorize/else?fixture=1",
        }.get(
            change,
            "https://auth.socrat.alchemmist.xyz/application/o/authorize/?fixture=1",
        )
        data = (
            b"\n302\n" + loc.encode()
            if len(seen) == 1
            else b"404 page not found\n\n404\n"
            if change != "accepted-health"
            else b"ok\n200\n"
        )
        return subprocess.CompletedProcess(args, 0, data, b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert (bot.wire("192.0.2.1") == "matched") == (change == "none")
    assert seen == ["https://" + bot.HOST + p for p in ("/", "/healthz")]


def test_webhook_pin_is_separate_from_three_working_web_paths():
    from ci.quality import socrat_bot_delivery as bot

    ips = {"home": "192.0.2.1", "nl": "192.0.2.2", "moscow": "192.0.2.3"}
    values = {"telegram": {"webhookURL": bot.URL, "webhookIP": ips["nl"]}}
    assert bot.pin(ips, values, (bot.URL, ips["nl"])) == "nl"
    for settings in [(bot.URL, ips["home"]), ("https://other.invalid", ips["nl"])]:
        with pytest.raises(ValueError):
            bot.pin(ips, values, settings)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "wrong-origin",
        "wrong-callback",
        "plain",
        "reused-state",
        "reused-challenge",
        "open-auth",
        "duplicate",
        "extra-scope",
    ],
)
def test_openhands_public_auth_flow_never_follows_or_replays(fault, monkeypatch):
    from urllib.parse import urlencode

    from ci.quality import openhands_public_auth as probe

    calls = []

    def run(args, **kwargs):
        assert (
            "--location" not in args
            and "--insecure" not in args
            and "--cookie" not in args
            and args[:4] == ["curl", "--disable", "--noproxy", "*"]
        )
        assert args[args.index("--resolve") + 1] == probe.HOST + ":443:192.0.2.1"
        calls.append(args[-1])
        n = len(calls)
        base = "https://" + probe.HOST
        if n == 3:
            assert args[-1] == base + "/oauth2/auth"
            return subprocess.CompletedProcess(
                args,
                0,
                b"Unauthorized\n\n" + (b"200" if fault == "open-auth" else b"401") + b"\n",
                b"",
            )
        assert args[-1] == base + "/"
        params = {
            "response_type": "code",
            "client_id": "fixture",
            "approval_prompt": "auto",
            "scope": "openid profile groups offline_access"
            + (" other" if fault == "extra-scope" else ""),
            "redirect_uri": probe.CALLBACK if fault != "wrong-callback" else base + "/other",
            "code_challenge_method": "plain" if fault == "plain" else "S256",
            "state": str(1 if fault == "reused-state" else n),
            "code_challenge": ("A" if n == 1 or fault == "reused-challenge" else "B") * 43,
        }
        origin = "other.invalid" if fault == "wrong-origin" else "auth.socrat.alchemmist.xyz"
        url = (
            "https://"
            + origin
            + "/application/o/authorize/?"
            + urlencode(params)
            + ("&state=other" if fault == "duplicate" else "")
        )
        return subprocess.CompletedProcess(args, 0, b"\n302\n" + url.encode(), b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert (probe.check("192.0.2.1") == "matched") == (fault is None)


@pytest.mark.parametrize(
    "frame,want",
    [
        (b'{"enabled":true,"ssoOnly":true}\n200 application/json', "matched"),
        (
            b'{"enabled":true,"ssoOnly":1}\n200 application/json',
            "unexpected-application-response",
        ),
        (
            b'{"enabled":true,"ssoOnly":false}\n200 application/json',
            "unexpected-application-response",
        ),
        (
            b'{"enabled":false,"enabled":true,"ssoOnly":true}\n200 application/json',
            "unexpected-application-response",
        ),
        (
            b'{"detail":"Not authenticated"}\n401 application/json',
            "unexpected-application-response",
        ),
    ],
)
def test_monori_native_mode_and_denial_are_distinct(monkeypatch, frame, want):
    from types import SimpleNamespace

    seen = []

    def run(args, **kwargs):
        assert args[args.index("--resolve") + 1] == "monori.alchemmist.xyz:443:192.0.2.1"
        assert not {"--location", "--insecure", "--cookie", "--data", "--user"} & set(args)
        frames = {
            "https://monori.alchemmist.xyz/api/auth/me": b'{"detail":"Not authenticated"}\n401 application/json',
            "https://monori.alchemmist.xyz/api/auth/oidc/status": frame,
        }
        seen.append(args[-1])
        return subprocess.CompletedProcess(args, 0, frames[args[-1]])

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert checks.check(checks.MONORI, "192.0.2.1") == want
    assert seen == [
        "https://monori.alchemmist.xyz/api/auth/me",
        "https://monori.alchemmist.xyz/api/auth/oidc/status",
    ]


@pytest.mark.parametrize(
    ("denial", "redirect", "want"),
    [
        (
            b'{"detail":"Authentication required"}\n401 application/json',
            b"\n303 \n/auth/login?next=%2F",
            "matched",
        ),
        (
            b'{"detail":"Authentication required"}\n401 application/json',
            b"x" * (checks.LIMIT + 1) + b"\n303 \n/auth/login?next=%2F",
            "invalid-response",
        ),
        (
            b'{"detail":"Authentication required"}\n200 application/json',
            b"",
            "unexpected-application-response",
        ),
        (
            b'{"detail":"no","detail":"Authentication required"}\n401 application/json',
            b"",
            "unexpected-application-response",
        ),
        (
            b'{"detail":"Authentication required"}\n401 application/json',
            b"\n303 \n//other/auth/login",
            "unexpected-login-target",
        ),
        (
            b'{"detail":"Authentication required"}\n401 application/json',
            b"\n302 \n/auth/login?next=%2F",
            "unexpected-login-status",
        ),
    ],
)
def test_lms_native_denial_then_relative_redirect(monkeypatch, denial, redirect, want):
    from types import SimpleNamespace

    paths = []

    def run(args, **kwargs):
        fixed = {
            "https://lms.alchemmist.xyz/api/me": "/api/me",
            "https://lms.alchemmist.xyz/": "/",
        }
        assert args[-1] in fixed, "unexpected LMS probe URL"
        path = fixed[args[-1]]
        paths.append(path)
        assert args[-1] == "https://lms.alchemmist.xyz" + path
        assert args[args.index("--resolve") + 1] == "lms.alchemmist.xyz:443:192.0.2.1"
        assert ("%header{location}" in args[args.index("--write-out") + 1]) == (path == "/")
        assert not {"--cookie", "--insecure", "--location"} & set(args)
        return subprocess.CompletedProcess(args, 0, denial if path == "/api/me" else redirect)

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert checks.check(checks.LMS, "192.0.2.1") == want
    assert paths == (["/api/me", "/"] if redirect else ["/api/me"])


def test_lms_login_timeout_is_not_a_redirect_result(monkeypatch):
    from types import SimpleNamespace

    def run(args, *, timeout, capture_output, check):
        assert timeout == 9 and capture_output and not check
        assert args[-1] == "https://lms.alchemmist.xyz/"
        return subprocess.CompletedProcess(args, 28, b"\n303 \n/auth/login?next=%2F")

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert checks._path(checks.LMS, "192.0.2.1", "/") == "timeout"


@pytest.mark.parametrize(
    "path,reply,ok",
    [
        ("/api/heartbeat", b'{"ok":true}\n200 application/json', True),
        ("/api/heartbeat", b'{"ok":1}\n200 application/json', False),
        ("/api/heartbeat", b'{"ok":false,"ok":true}\n200 application/json', False),
        (
            "/api/websites",
            b'{"error":{"message":"Unauthorized","code":"unauthorized","status":401}}\n401 application/json',
            True,
        ),
        (
            "/api/websites",
            b'{"error":{"message":"Unauthorized","code":"unauthorized","status":401.0}}\n401 application/json',
            False,
        ),
        ("/api/websites", b"[]\n200 application/json", False),
        ("/script.js", b"fixture\n200 application/javascript; charset=UTF-8", True),
        ("/script.js", b"drift\n200 application/javascript", False),
        ("/script.js", b"fixture\n200 text/html", False),
    ],
)
def test_umami_requires_native_denial_heartbeat_and_reviewed_bytes(monkeypatch, path, reply, ok):
    import hashlib

    monkeypatch.setattr(checks, "UMAMI_SCRIPT", hashlib.sha256(b"fixture").hexdigest())

    def run(args, **kwargs):
        assert args[-1] == "https://" + checks.UMAMI + path
        assert args[args.index("--resolve") + 1] == checks.UMAMI + ":443:192.0.2.1"
        return subprocess.CompletedProcess(args, 0, reply)

    monkeypatch.setattr(subprocess, "run", run)
    assert (checks._path(checks.UMAMI, "192.0.2.1", path) == "matched") is ok


def test_reviewed_umami_digest_has_sha256_shape():
    import re

    assert re.fullmatch(r"[0-9a-f]{64}", checks.UMAMI_SCRIPT)


def test_wishlist_static_controls_never_request_lists_or_metrics(monkeypatch):
    import hashlib

    css = b"x" * 17556
    monkeypatch.setattr(checks, "WISHLIST_CSS_SHA256", hashlib.sha256(css).hexdigest())
    for first, last, expected in [
        (css, b'{"detail":"Not Found"}\n404 application/json', "matched"),
        (css, b"{}\n404 application/json", "unexpected-static-response"),
        (
            css,
            b'{"detail":"Not Found"}\n200 application/json',
            "unexpected-static-response",
        ),
        (css[:-1] + b"y", None, "unexpected-static-response"),
    ]:
        urls = []

        def run(args, **kwargs):
            assert args[args.index("--resolve") + 1] == "wishlist.alchemmist.xyz:443:192.0.2.1"
            assert not {"--cookie", "--location", "--insecure"} & set(args)
            urls.append(args[-1])
            body = first + b"\n200 text/css" if len(urls) == 1 else last
            return subprocess.CompletedProcess(args, 0, body)

        monkeypatch.setattr(
            checks,
            "subprocess",
            SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
        )
        assert checks.check(checks.WISHLIST, "192.0.2.1") == expected
        assert urls == ["https://wishlist.alchemmist.xyz/static/style.css"] + (
            ["https://wishlist.alchemmist.xyz/static/ingress-witness-absent.css"] if last else []
        )


@pytest.mark.parametrize(
    "length,want",
    [
        (17555, "unexpected-static-response"),
        (17556, "matched"),
        (17557, "unexpected-static-response"),
    ],
)
def test_wishlist_size_pin_is_independent_of_digest(monkeypatch, length, want):
    import hashlib

    css = b"x" * length
    monkeypatch.setattr(checks, "WISHLIST_CSS_SHA256", hashlib.sha256(css).hexdigest())

    def run(args, **kwargs):
        assert args[-1] == "https://wishlist.alchemmist.xyz/static/style.css"
        return subprocess.CompletedProcess(args, 0, css + b"\n200 text/css")

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert checks._path(checks.WISHLIST, "192.0.2.1", checks.PATHS[checks.WISHLIST]) == want


@pytest.mark.parametrize("suffix,want", [(b"", "matched"), (b"\n", "unexpected-static-response")])
def test_wishlist_missing_file_pins_bytes_but_not_mime_parameters(monkeypatch, suffix, want):
    def run(args, **kwargs):
        assert args[-1] == "https://wishlist.alchemmist.xyz/static/ingress-witness-absent.css"
        return subprocess.CompletedProcess(
            args,
            0,
            b'{"detail":"Not Found"}' + suffix + b"\n404 application/json; charset=utf-8",
        )

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert checks._path(checks.WISHLIST, "192.0.2.1", checks.WISHLIST_MISSING) == want


@pytest.mark.parametrize(
    "root,missing,want",
    [
        (
            b'{"status":"ok"}\n200 application/json',
            b'{"detail":"Not Found"}\n404 application/json; charset=utf-8',
            True,
        ),
        (b'{"status":"bad","status":"ok"}\n200 application/json', None, False),
        (b'{"status":"ok","extra":1}\n200 application/json', None, False),
        (
            b'{"status":"ok"}\n200 application/json',
            b'{"detail":"Not Found"}\n200 application/json',
            False,
        ),
        (
            b'{"status":"ok"}\n200 application/json',
            b"404 page not found\n404 text/plain",
            False,
        ),
    ],
)
def test_pr_agent_fixed_read_only_pair(monkeypatch, root, missing, want):
    from types import SimpleNamespace

    paths = ["https://pr-agent.socrat.alchemmist.xyz/"] + (
        ["https://pr-agent.socrat.alchemmist.xyz/closed-probe-does-not-exist"] if missing else []
    )
    seen = []

    def run(args, **kwargs):
        assert (
            args[-1] == paths[len(seen)]
            and args[args.index("--resolve") + 1] == "pr-agent.socrat.alchemmist.xyz:443:192.0.2.1"
        )
        assert not set(args) & {
            "--data",
            "--request",
            "--location",
            "--insecure",
            "--cookie",
            "--user",
        }
        seen.append(args[-1])
        return subprocess.CompletedProcess(args, 0, root if len(seen) == 1 else missing)

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert (checks.check(checks.PR_AGENT, "192.0.2.1") == "matched") is want
    assert seen == paths


@pytest.mark.parametrize(
    "host,path,wire,want",
    [
        (
            checks.KUMA,
            "/",
            b"{}\n302 application/json\nhttps://status.alchemmist.xyz/",
            False,
        ),
        (checks.STATUS, "/status/socrat", b"\n302 text/html\n/", True),
        (checks.STATUS, "/status/socrat", b"{}\n302 application/json\n/", False),
        (
            checks.STATUS,
            "/status/socrat",
            b"\n302 text/html\nhttps://status.alchemmist.xyz/",
            False,
        ),
        (checks.KUMA, "/", b"\n302 text/html\nhttps://status.alchemmist.xyz/", True),
        (checks.KUMA, "/", b"\n301 text/html\nhttps://status.alchemmist.xyz/", False),
        (checks.STATUS, "/closed-policy-check", b"\n404 text/html\n", True),
        (checks.STATUS, "/closed-policy-check", b"\n404 text/html\n/other", False),
        (checks.STATUS, "/closed-policy-check", b"\n404 text/plain\n", False),
        (
            checks.STATUS,
            "/api/v1/config",
            b'{"authenticated":true,"announcements":[],"oidc":false}\n200 application/json\n',
            True,
        ),
        (
            checks.STATUS,
            "/api/v1/config",
            b'{"authenticated":1,"announcements":[],"oidc":false}\n200 application/json\n',
            False,
        ),
        (
            checks.STATUS,
            "/api/v1/config",
            b'{"authenticated":false,"authenticated":true,"announcements":[],"oidc":false}\n200 application/json\n',
            False,
        ),
    ],
)
def test_status_policy_peer(monkeypatch, host, path, wire, want):
    from types import SimpleNamespace

    assert path in (checks.PATHS[host], *checks.ADDITIONAL.get(host, ()))

    def run(args, **kwargs):
        assert (
            args[args.index("--write-out") + 1]
            == r"\n%{response_code} %{content_type}\n%header{location}" + checks.CURL_PHASES
        )
        assert (
            args[-1] == "https://" + host + path
            and args[args.index("--resolve") + 1] == host + ":443:192.0.2.1"
        )
        assert not {
            "--location",
            "--insecure",
            "--cookie",
            "--data",
            "--request",
        } & set(args)
        return subprocess.CompletedProcess(args, 0, wire)

    monkeypatch.setattr(
        checks,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert (checks._path(host, "192.0.2.1", path) == "matched") is want


def test_real_curl_location_framing_with_and_without_header(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from types import SimpleNamespace

    seen = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/status/socrat"
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Content-Type", "text/html")
            if len(seen) == 1:
                self.send_header("Location", "/")
            self.end_headers()
            self.wfile.write(b"policy body\n302 text/html\n/\n")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server:
        t = Thread(target=server.serve_forever, daemon=True)
        t.start()

        def run(args, **kwargs):
            # Exercise curl's actual write-out expansion on loopback, not external TLS.
            fmt = args[args.index("--write-out") + 1]
            return subprocess.run(
                [
                    "curl",
                    "--disable",
                    "--noproxy",
                    "*",
                    "--silent",
                    "--proto",
                    "=http",
                    "--max-time",
                    "3",
                    "--write-out",
                    fmt,
                    f"http://127.0.0.1:{server.server_port}/status/socrat",
                ],
                **kwargs,
            )

        monkeypatch.setattr(
            checks,
            "subprocess",
            SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
        )
        try:
            assert [
                checks._path(checks.STATUS, "192.0.2.1", "/status/socrat") for _ in range(2)
            ] == ["matched", "unexpected-status-location"]
        finally:
            server.shutdown()
            t.join(3)
    assert seen == ["/status/socrat"] * 2


def test_status_policy_paths_are_disjoint_and_fully_classified():
    redirects = set(checks.STATUS_REDIRECTS)
    nonredirects = {
        (checks.STATUS, checks.PATHS[checks.STATUS]),
        (checks.STATUS, checks.STATUS_DENIED),
    }
    assert redirects == {(checks.STATUS, "/status/socrat"), (checks.KUMA, "/")}
    assert len(nonredirects) == 2 and redirects.isdisjoint(nonredirects)
    assert redirects | nonredirects == {
        (host, path)
        for host in (checks.STATUS, checks.KUMA)
        for path in (checks.PATHS[host], *checks.ADDITIONAL.get(host, ()))
    }


@pytest.mark.parametrize(
    "host,path,response,ok",
    [
        (
            checks.N8N,
            "/rest/workflows",
            b'{"status":"error","message":"Unauthorized"}\n401 application/json',
            True,
        ),
        (
            checks.N8N,
            "/rest/workflows",
            b'{"status":"error","message":"Unauthorized"}\n404 application/json',
            False,
        ),
        (checks.SEARCH, "/healthz", b"OK\n200 text/plain", True),
        (checks.SEARCH, "/healthz", b"OK\n200 text/html", False),
        ("fq.alchemmist.xyz", "/", b"<title>Funny cats</title>\n200 text/html", False),
        (
            checks.IDP,
            checks.DISCOVERY,
            b'{"issuer":"https://wrong.invalid/"}\n200 application/json',
            False,
        ),
        (checks.WEBUI_ALIAS, "/health", b'{"status":false}\n200 application/json', False),
        (checks.WEBUI, "/health", b'{"status":1}\n200 application/json', False),
        (
            checks.GRAFANA,
            "/api/user",
            b'{"messageId":"auth.unauthorized","statusCode":401}\n401 application/json',
            True,
        ),
        (checks.RANCHER, "/ping", b"pong\n200 text/plain", True),
        (checks.IMG, "/healthz", b"\n204 ", True),
        (checks.IMG, "/healthz", b"wrong\n204 ", False),
    ],
)
def test_extra_public_read_contracts(monkeypatch, host, path, response, ok):
    assert path in (checks.PATHS[host], *checks.ADDITIONAL.get(host, ()))
    monkeypatch.setattr(
        checks.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=response, returncode=0),
    )
    assert (checks._path(host, "192.0.2.1", path) == "matched") is ok


@pytest.mark.parametrize(
    "suffix,matched",
    [
        (b"206 image/png\nbytes 0-31/121274", True),
        (b"200 image/png\nbytes 0-31/121274", False),
        (b"206 image/png\nbytes 1-32/121274", False),
    ],
)
def test_reader_requires_exact_partial_content(monkeypatch, suffix, matched):
    import hashlib

    prefix = bytes(range(32))
    monkeypatch.setattr(checks, "PREFIX_SHA", hashlib.sha256(prefix).hexdigest())

    def run(args, **kwargs):
        assert "%header{content-range}" in args[args.index("--write-out") + 1]
        assert args[args.index("--range") + 1] == "0-31"
        return SimpleNamespace(stdout=prefix + b"\n" + suffix, returncode=0)

    monkeypatch.setattr(checks.subprocess, "run", run)
    for host in checks.PUBLIC_READERS:
        assert (checks._path(host, "192.0.2.1", checks.PUBLIC_PNG) == "matched") is matched


def test_native_login_validates_host_binding_and_pkce():
    from urllib.parse import urlencode

    fields = {
        "redirect_uri": "https://" + checks.BOT + "/oauth/callback",
        "scope": "openid groups",
        "state": "x",
        "nonce": "n",
        "code_challenge": "a" * 43,
        "code_challenge_method": "S256",
        "response_type": "code",
        "client_id": "socrat-bot",
    }
    loc = (checks.OIDC_BASE + "authorize/?" + urlencode(fields)).encode()
    assert checks.native_login(checks.BOT, loc)
    assert not checks.native_login(checks.SPI, loc)
    assert not checks.native_login(checks.BOT, loc.replace(b"S256", b"plain"))
    assert not checks.native_login(checks.BOT, loc + b"&nonce=other")


@pytest.mark.parametrize(
    "status,expected",
    [
        (b"502 text/plain", "unexpected-login-http-502"),
        (b"302 ", "unexpected-login-contract"),
        (b"malformed", "invalid-response"),
    ],
)
def test_login_diagnostic_never_echoes_redirect_or_body(monkeypatch, status, expected):
    frame = b"private fixture body\n" + status + b"\nhttps://wrong.invalid/?state=private"

    def run(args, **kwargs):
        assert "%header{location}" in args[args.index("--write-out") + 1]
        assert "--location" not in args and "-L" not in args
        return SimpleNamespace(stdout=frame, returncode=0)

    monkeypatch.setattr(checks.subprocess, "run", run)
    for host, path in [(checks.SPI, "/login"), (checks.BOT, "/")]:
        assert checks._path(host, "192.0.2.1", path) == expected


@pytest.mark.parametrize(
    "frame,verdict",
    [
        (b"0.000000 0.000000 0.000000 0", "timeout-before-tcp"),
        (b"0.100000 0.000000 0.000000 0", "timeout-before-tls"),
        (b"0.100000 0.200000 0.000000 0", "timeout-before-response"),
        (b"0.100000 0.200000 0.300000 0", "timeout-after-first-byte"),
        (b"0.100000 0.200000 0.300000 120", "timeout-after-body-start"),
        (b"0.000000 0.000000 0.000000 123", "timeout"),
        (b"unexpected response data", "timeout"),
    ],
)
def test_timeout_milestones_never_emit_remote_text(frame, verdict):
    assert checks.timeout_phase(b"wire-phase " + frame) == verdict


@pytest.mark.parametrize(
    "answers,expected,count",
    [
        ([[]], "not-exclusive", 0),
        ([["192.0.2.1", "::1"]], "not-exclusive", 0),
        ([["192.0.2.1"], ["192.0.2.2"]], "dns-not-confirmed-after-https", 1),
        ([["192.0.2.1"], ["192.0.2.1"]], "client-contract-matched", 1),
    ],
)
def test_survivor_client_never_follows_mixed_or_stale_dns(monkeypatch, answers, expected, count):
    from ci.quality import public_survivor_client as client

    it = iter(answers)
    calls = []
    monkeypatch.setattr(
        client.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (ip, 443)) for ip in next(it)]
    )
    monkeypatch.setattr(client, "check", lambda h, ip: calls.append((h, ip)) or "matched")
    assert client.sample("example.invalid", "192.0.2.1") == expected
    assert calls == [("example.invalid", "192.0.2.1")] * count
