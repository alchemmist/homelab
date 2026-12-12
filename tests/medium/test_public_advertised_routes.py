"""Contract tests for the advertised public routes of every hosted service.

Each test replaces the process runner with a fixture that reproduces the exact
wire frame the service sends, then asserts the verdict the checker derives from
it. The fixtures are strict on purpose: a probe that asks for a different URL,
follows a redirect, or drops ``--resolve`` fails inside the fixture instead of
reporting a misleading verdict.

Module-shape notes owned here because the shapes are module-level: the checker
builds argv as plain strings and reads curl's stdout as bytes, and a fixture
replies with a completed process (one test substitutes a stub carrying only
stdout and returncode, which is all the checker reads). The verdict and DNS
aliases are the checker's own spellings, so a fixture can never drift from
what it reads; every probe is pinned to the TEST-NET-1 entrance address
FIXED_PEER, never to DNS. The checker-pinned constants below are spelled out
individually so each fixture can say why its reply matches.
"""

from __future__ import annotations

import hashlib
import subprocess
from hashlib import sha256
from types import ModuleType, SimpleNamespace
from typing import Protocol, TypedDict, override

import pytest

from ci.quality import public_advertised_routes as checks
from ci.quality.public_web_catalog import CATALOG

Argv = list[str]
CurlStdout = bytes | str
Completed = subprocess.CompletedProcess[CurlStdout] | SimpleNamespace


class Runner(Protocol):
    """The process runner the checker calls, in the shape the checker calls it.

    The checker resolves ``subprocess.run`` and calls it with argv plus the
    ``capture_output`` / ``timeout`` / ``check`` keywords. Those three are named
    here with the types ``subprocess.run`` itself declares. The options are
    spelled as keyword arguments rather than ``Callable[..., Completed]``
    because the strict mypy config disallows explicit ``Any``, which ``...``
    expands to for every unlisted parameter.
    """

    def __call__(
        self,
        args: Argv,
        *,
        capture_output: bool = ...,
        timeout: float = ...,
        check: bool = ...,
    ) -> Completed: ...


Verdict = checks.Verdict
DnsAnswers = checks.DnsAnswers
DnsObservation = checks.DnsObservation
DnsRead = tuple[str, DnsObservation]

FIXED_PEER = "192.0.2.1"

CHECK_TIMEOUT_SECONDS = 9
OPENHANDS_AUTHORIZE_CALL = 3
STATUS_ROUTE_COUNT = 2
REAL_CURL_TIMEOUT_SECONDS = 3.0
SERVER_JOIN_TIMEOUT_SECONDS = 3
WISHLIST_CSS_LENGTH = 23325


class RunArgs(TypedDict, total=False):
    """Keyword arguments the checker passes to the process runner."""

    timeout: int
    capture_output: bool
    check: bool


CURL_BASE_ARGV = ["curl", "--disable", "--noproxy", "*"]
STATEFUL_FLAGS = frozenset(
    {"--location", "--insecure", "--cookie", "--data", "--request", "--user"}
)


def assert_anonymous_read(args: Argv, host: str) -> None:
    """Assert ``args`` is a pinned, anonymous, non-following HTTPS read of ``host``.

    The required prefix is CURL_BASE_ARGV: proxy bypass and no ambient
    configuration, so a fixture reply is attributable to the pinned peer
    alone. STATEFUL_FLAGS lists the flags that would turn an anonymous read
    into a stateful or write request. Split into separate assertions so a
    failure names the single property that broke, rather than pointing at the
    whole conjunction as the old fixtures did.
    """
    assert args[:4] == CURL_BASE_ARGV
    assert args[args.index("--resolve") + 1] == f"{host}:443:{FIXED_PEER}"
    assert not set(args) & set(STATEFUL_FLAGS)


def path_verdict(host: str, path: str) -> Verdict:
    """Return the verdict the checker derives from one fixed-peer path probe.

    :func:`check` sweeps a whole host; these contracts are per path, so they
    drive the checker's single-path probe directly. The pinned peer and argument
    order live here rather than being repeated at 70 call sites.
    """
    return checks.probe_path(host, FIXED_PEER, path)


def host_verdict(host: str) -> Verdict:
    """Return the verdict the checker derives from a whole-host sweep."""
    return checks.check(host, FIXED_PEER)


def completed(args: Argv, stdout: bytes, stderr: bytes = b"") -> Completed:
    """Return a successful completed process for a fixture reply."""
    return subprocess.CompletedProcess(args, 0, stdout, stderr)


def stub_process(monkeypatch: pytest.MonkeyPatch, target: ModuleType, runner: Runner) -> None:
    """Replace the module's process runner, keeping TimeoutExpired reachable."""
    monkeypatch.setattr(
        target,
        "subprocess",
        SimpleNamespace(run=runner, TimeoutExpired=subprocess.TimeoutExpired),
    )


@pytest.mark.parametrize(
    ("path", "reply", "ok"),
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
def test_remark_public_response(
    monkeypatch: pytest.MonkeyPatch, path: str, reply: bytes, *, ok: bool
) -> None:
    monkeypatch.setattr(checks, "REMARK_EMBED_SHA256", sha256(b"fixture").hexdigest())

    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[-1] == "https://" + checks.REMARK + path
        return subprocess.CompletedProcess(args, 0, reply)

    stub_process(monkeypatch, checks, run)
    assert (path_verdict(checks.REMARK, path) == "matched") is ok


@pytest.mark.parametrize(
    ("host", "status", "body", "want"),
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
def test_fresh_anonymous_fixed_peer(
    monkeypatch: pytest.MonkeyPatch, host: str, status: str, body: bytes, want: str
) -> None:
    def run(args: Argv, **_process_options: object) -> Completed:
        assert_anonymous_read(args, host)
        assert args[-1] == "https://" + host + checks.PATHS[host]
        return completed(args, body + b"\n" + status.encode())

    monkeypatch.setattr(subprocess, "run", run)
    assert path_verdict(host, checks.PATHS[host]) == want


@pytest.mark.parametrize(
    ("path", "frame", "want"),
    [
        ("/healthz", b"\n204 ", "matched"),
        ("/healthz", b"unexpected\n204 ", "unexpected-application-response"),
        ("/unreviewed", b"\n204 ", "unexpected-application-response"),
    ],
)
def test_kosm_health_contract(
    monkeypatch: pytest.MonkeyPatch, path: str, frame: bytes, want: str
) -> None:
    """Require a reviewed path and an exact response from the pinned HTTPS peer."""
    host = "kosm.apps.socrat.alchemmist.xyz"

    def run(args: Argv, **_process_options: object) -> Completed:
        assert_anonymous_read(args, host)
        return completed(args, frame)

    monkeypatch.setattr(subprocess, "run", run)
    assert path_verdict(host, path) == want


def test_no_dns_derived_connection_or_partial_acceptance() -> None:
    routes = {FIXED_PEER: "matched", "192.0.2.2": "tls-handshake-failed"}
    good = {"A": [FIXED_PEER], "AAAA": []}
    bad = {"A": list(routes), "AAAA": []}
    assert checks.verdict(good, good, routes) == "advertised-paths-matched"
    assert checks.verdict(bad, bad, routes) == "advertised-path-not-verified"
    assert checks.verdict(bad, good, routes) == "dns-changed"
    incomplete: list[DnsAnswers] = [
        {"A": None, "AAAA": []},
        {"A": [], "AAAA": []},
        {"A": [FIXED_PEER], "AAAA": None},
        {"A": [FIXED_PEER], "AAAA": ["::1"]},
        {"A": ["192.0.2.4"], "AAAA": []},
    ]
    for answers in incomplete:
        assert checks.verdict(answers, answers, routes) != "advertised-paths-matched"


def test_shared_home_dns_must_not_skip_direct_monori_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    import yaml

    ips = {v["publicIP"] for v in yaml.safe_load(CATALOG.read_text())["replicas"].values()}
    called: list[tuple[str, str]] = []

    def record(host: str, ip: str) -> str:
        """Record the probe the checker attempted and report it as verified."""
        called.append((host, ip))
        return "matched"

    monkeypatch.setattr(checks, "check", record)
    monkeypatch.setattr(
        checks,
        "observe",
        lambda site, _ip, hosts: (
            site,
            {
                h + "/" + p: {"A": ["109.173.40.247"], "AAAA": []}
                for h in hosts
                for p in ("tcp", "udp")
            },
        ),
    )
    assert checks.main() == 0
    assert {ip for host, ip in called if host == checks.MONORI} == ips
    assert set(json.loads(capsys.readouterr().out)["https"][checks.MONORI]) == ips


@pytest.mark.parametrize(
    ("body", "expected"),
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
def test_wiki_anonymous_contract(
    monkeypatch: pytest.MonkeyPatch, body: bytes, expected: str
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 0, body + b"\n200 application/json", b""
        ),
    )
    assert host_verdict(checks.WIKI) == expected


@pytest.mark.parametrize("broken", [False, True])
def test_priority_dns_requires_all_direct_routes(
    monkeypatch: pytest.MonkeyPatch, *, broken: bool
) -> None:
    monkeypatch.setattr(
        checks,
        "check",
        lambda host, _ip: "tls-handshake-failed" if broken and host == checks.WIKI else "matched",
    )
    monkeypatch.setattr(
        checks,
        "observe",
        lambda site, _ip, hosts: (
            site,
            {
                h + "/" + p: {"A": ["91.189.82.238"], "AAAA": []}
                for h in hosts
                for p in ("tcp", "udp")
            },
        ),
    )
    assert checks.main() == int(broken)


@pytest.mark.parametrize("fault", [None, "same", "cross", "ambiguous", "missing", "unknown"])
def test_tls_domain_requires_positive_and_negative_controls(fault: str | None) -> None:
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
def test_native_auth_and_slash_boundaries_on_same_peer(
    monkeypatch: pytest.MonkeyPatch, fault: str | None
) -> None:
    results = {
        "/v2/": b'{"errors":[{"code":"UNAUTHORIZED"}]}\n401 application/json\n' + checks.CHALLENGE,
        "/v2": b"<title>Harbor</title>\n200 text/html",
        "/api/v2.0/ping": b"Pong\n200 text/plain",
        "/api/version": b'{"Version":"v3.2.1+abc"}\n200 application/json',
        "/api/v1/applications": (
            b'{"code":16,"error":"no session information",'
            b'"message":"no session information"}\n401 application/json'
        ),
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

    def run(args: Argv, **_process_options: object) -> Completed:
        from urllib.parse import urlsplit

        url = urlsplit(args[-1])
        assert url.hostname is not None
        assert args[args.index("--resolve") + 1] == f"{url.hostname}:443:192.0.2.1"
        assert ("%header{www-authenticate}" in args[-2]) == (url.path == "/v2/")
        assert "--location" not in args
        return subprocess.CompletedProcess(args, 0, results[url.path], b"")

    monkeypatch.setattr(subprocess, "run", run)
    h = host_verdict(checks.HARBOR)
    a = host_verdict(checks.ARGO)
    assert (h == "matched") == (
        fault not in ("wrong-realm", "registry-open", "slash-redirect", "ping-drift")
    )
    assert (a == "matched") == (fault not in ("anonymous-list", "wrong-version"))


@pytest.mark.parametrize(
    "change", ["none", "wrong-origin", "relative", "adjacent", "accepted-health"]
)
def test_bot_read_probe_never_follows_oauth_or_sends_a_webhook(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from ci.quality import socrat_bot_delivery as bot

    seen = []

    def run(args: Argv, **_process_options: object) -> Completed:
        assert_anonymous_read(args, bot.HOST)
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
    assert (bot.wire(FIXED_PEER) == "matched") == (change == "none")
    assert seen == ["https://" + bot.HOST + p for p in ("/", "/healthz")]


def test_webhook_pin_is_separate_from_three_working_web_paths() -> None:
    from ci.quality import socrat_bot_delivery as bot

    ips = {"home": FIXED_PEER, "nl": "192.0.2.2", "moscow": "192.0.2.3"}
    values = {"telegram": {"webhookURL": bot.URL, "webhookIP": ips["nl"]}}
    """Pin the webhook URL alongside one working wire path out of three.

    The negative rounds below hold because a webhook pointing elsewhere, or an
    address no single site owns, must not silently select a site.
    """
    assert bot.pin(ips, values, (bot.URL, ips["nl"])) == "nl"
    for settings in [(bot.URL, ips["home"]), ("https://other.invalid", ips["nl"])]:
        with pytest.raises(ValueError, match="unverified bot configuration"):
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
def test_openhands_public_auth_flow_never_follows_or_replays(
    fault: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from urllib.parse import urlencode

    from ci.quality import openhands_public_auth as probe

    calls = []

    def run(args: Argv, **_process_options: object) -> Completed:
        assert_anonymous_read(args, probe.HOST)
        calls.append(args[-1])
        n = len(calls)
        base = "https://" + probe.HOST
        if n == OPENHANDS_AUTHORIZE_CALL:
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
    assert (probe.check(FIXED_PEER) == "matched") == (fault is None)


@pytest.mark.parametrize(
    ("frame", "want"),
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
def test_monori_native_mode_and_denial_are_distinct(
    monkeypatch: pytest.MonkeyPatch, frame: bytes, want: str
) -> None:
    seen = []

    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[args.index("--resolve") + 1] == "monori.alchemmist.xyz:443:192.0.2.1"
        assert not {"--location", "--insecure", "--cookie", "--data", "--user"} & set(args)
        frames = {
            f"https://{checks.MONORI}{checks.PATHS[checks.MONORI]}": (
                b'{"detail":"Not authenticated"}\n401 application/json'
            ),
            "https://monori.alchemmist.xyz/api/auth/oidc/status": frame,
        }
        seen.append(args[-1])
        return subprocess.CompletedProcess(args, 0, frames[args[-1]])

    stub_process(monkeypatch, checks, run)
    assert host_verdict(checks.MONORI) == want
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
def test_lms_native_denial_then_relative_redirect(
    monkeypatch: pytest.MonkeyPatch, denial: bytes, redirect: bytes, want: str
) -> None:
    paths = []

    def run(args: Argv, **_process_options: object) -> Completed:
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

    stub_process(monkeypatch, checks, run)
    assert host_verdict(checks.LMS) == want
    assert paths == (["/api/me", "/"] if redirect else ["/api/me"])


def test_lms_login_timeout_is_not_a_redirect_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return code 28 must classify as "timeout" even with a redirect body.

    The checker's own timeout/anonymous flags are pinned by
    test_probe_argv_is_anonymous_and_pinned; this fixture grades the verdict a
    timeout return code produces, so only the URL matters here.
    """

    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[-1] == "https://lms.alchemmist.xyz/"
        return subprocess.CompletedProcess(args, 28, b"\n303 \n/auth/login?next=%2F")

    stub_process(monkeypatch, checks, run)
    assert path_verdict(checks.LMS, "/") == "timeout"


@pytest.mark.parametrize(
    ("path", "reply", "ok"),
    [
        ("/api/heartbeat", b'{"ok":true}\n200 application/json', True),
        ("/api/heartbeat", b'{"ok":1}\n200 application/json', False),
        ("/api/heartbeat", b'{"ok":false,"ok":true}\n200 application/json', False),
        (
            "/api/websites",
            b'{"error":{"message":"Unauthorized","code":"unauthorized","status":401}}'
            b"\n401 application/json",
            True,
        ),
        (
            "/api/websites",
            b'{"error":{"message":"Unauthorized","code":"unauthorized","status":401.0}}'
            b"\n401 application/json",
            False,
        ),
        ("/api/websites", b"[]\n200 application/json", False),
        ("/script.js", b"fixture\n200 application/javascript; charset=UTF-8", True),
        ("/script.js", b"drift\n200 application/javascript", False),
        ("/script.js", b"fixture\n200 text/html", False),
    ],
)
def test_umami_requires_native_denial_heartbeat_and_reviewed_bytes(
    monkeypatch: pytest.MonkeyPatch, path: str, reply: bytes, *, ok: bool
) -> None:
    import hashlib

    monkeypatch.setattr(checks, "UMAMI_SCRIPT", hashlib.sha256(b"fixture").hexdigest())

    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[-1] == "https://" + checks.UMAMI + path
        assert args[args.index("--resolve") + 1] == checks.UMAMI + ":443:192.0.2.1"
        return subprocess.CompletedProcess(args, 0, reply)

    monkeypatch.setattr(subprocess, "run", run)
    assert (path_verdict(checks.UMAMI, path) == "matched") is ok


def test_reviewed_umami_digest_has_sha256_shape() -> None:
    import re

    assert re.fullmatch(r"[0-9a-f]{64}", checks.UMAMI_SCRIPT)


def test_wishlist_static_controls_never_request_lists_or_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    """Sweep the pinned CSS digest, then a witness 404, never lists or metrics.

    Each round is a tuple of (stylesheet bytes, second reply, expected verdict);
    a digest mismatch on the first request must stop the sweep before the
    witness file is ever requested.
    """
    css = b"x" * WISHLIST_CSS_LENGTH
    monkeypatch.setattr(checks, "WISHLIST_CSS_SHA256", hashlib.sha256(css).hexdigest())
    rounds: list[tuple[bytes, bytes | None, str]] = [
        (css, b'{"detail":"Not Found"}\n404 application/json', "matched"),
        (css, b"{}\n404 application/json", "unexpected-static-response"),
        (
            css,
            b'{"detail":"Not Found"}\n200 application/json',
            "unexpected-static-response",
        ),
        (css[:-1] + b"y", None, "unexpected-static-response"),
    ]
    for sheet, missing_reply, expected in rounds:
        urls: Argv = []

        def make_runner(sheet: bytes, missing_reply: bytes | None, urls: Argv) -> Runner:
            """Build a runner bound to *this* round's replies, not the loop's next ones."""

            def run(args: Argv, **_process_options: object) -> Completed:
                assert_anonymous_read(args, checks.WISHLIST)
                urls.append(args[-1])
                body = sheet + b"\n200 text/css" if len(urls) == 1 else missing_reply
                assert body is not None, "witness requested after an unreviewed stylesheet"
                return completed(args, body)

            return run

        stub_process(monkeypatch, checks, make_runner(sheet, missing_reply, urls))
        assert host_verdict(checks.WISHLIST) == expected
        assert urls == [f"https://{checks.WISHLIST}{checks.PATHS[checks.WISHLIST]}"] + (
            [f"https://{checks.WISHLIST}{checks.WISHLIST_MISSING}"] if missing_reply else []
        )


@pytest.mark.parametrize(
    ("length", "want"),
    [
        (23324, "unexpected-static-response"),
        (23325, "matched"),
        (23326, "unexpected-static-response"),
    ],
)
def test_wishlist_size_pin_is_independent_of_digest(
    monkeypatch: pytest.MonkeyPatch, length: int, want: str
) -> None:
    import hashlib

    css = b"x" * length
    monkeypatch.setattr(checks, "WISHLIST_CSS_SHA256", hashlib.sha256(css).hexdigest())

    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[-1] == "https://wishlist.alchemmist.xyz/static/style.css"
        return subprocess.CompletedProcess(args, 0, css + b"\n200 text/css")

    stub_process(monkeypatch, checks, run)
    assert path_verdict(checks.WISHLIST, checks.PATHS[checks.WISHLIST]) == want


@pytest.mark.parametrize(
    ("suffix", "want"), [(b"", "matched"), (b"\n", "unexpected-static-response")]
)
def test_wishlist_missing_file_pins_bytes_but_not_mime_parameters(
    monkeypatch: pytest.MonkeyPatch, suffix: bytes, want: str
) -> None:
    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[-1] == "https://wishlist.alchemmist.xyz/static/ingress-witness-absent.css"
        return subprocess.CompletedProcess(
            args,
            0,
            b'{"detail":"Not Found"}' + suffix + b"\n404 application/json; charset=utf-8",
        )

    stub_process(monkeypatch, checks, run)
    assert path_verdict(checks.WISHLIST, checks.WISHLIST_MISSING) == want


@pytest.mark.parametrize(
    ("error", "ok"),
    [
        ({"code": "UNAUTHORIZED"}, True),
        ({"code": "UNAUTHORIZED", "message": "authentication required", "detail": None}, True),
        ({"code": "UNAUTHORIZED", "repositories": ["private"]}, False),
        ({"code": "UNAUTHORIZED", "message": []}, False),
        ({"code": "UNAUTHORIZED", "detail": {"token": "fixture"}}, False),
    ],
)
def test_registry_challenge_does_not_mask_unexpected_payload(
    monkeypatch: pytest.MonkeyPatch, error: dict[str, object], *, ok: bool
) -> None:
    import json

    def run(args: Argv, **_process_options: object) -> Completed:
        assert args[-1] == "https://" + checks.HARBOR + "/v2/"
        assert "--location" not in args
        assert "--user" not in args
        return subprocess.CompletedProcess(
            args,
            0,
            json.dumps({"errors": [error]}).encode()
            + b"\n401 application/json\n"
            + checks.CHALLENGE,
        )

    stub_process(monkeypatch, checks, run)
    assert (path_verdict(checks.HARBOR, "/v2/") == "matched") is ok


@pytest.mark.parametrize(
    ("root", "missing", "ok"),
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
def test_pr_agent_fixed_read_only_pair(
    monkeypatch: pytest.MonkeyPatch,
    root: bytes,
    missing: bytes | None,
    *,
    ok: bool,
) -> None:
    paths = ["https://pr-agent.socrat.alchemmist.xyz/"] + (
        ["https://pr-agent.socrat.alchemmist.xyz/closed-probe-does-not-exist"] if missing else []
    )
    seen: Argv = []

    def run(args: Argv, **_process_options: object) -> Completed:
        assert_anonymous_read(args, checks.PR_AGENT)
        assert args[-1] == paths[len(seen)]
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

    stub_process(monkeypatch, checks, run)
    assert (host_verdict(checks.PR_AGENT) == "matched") is ok
    assert seen == paths


@pytest.mark.parametrize(
    ("host", "path", "wire", "ok"),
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
            b'{"authenticated":false,"authenticated":true,'
            b'"announcements":[],"oidc":false}\n200 application/json\n',
            False,
        ),
    ],
)
def test_status_policy_peer(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    path: str,
    wire: bytes,
    *,
    ok: bool,
) -> None:
    """Grade one status/kuma policy path against its reviewed wire frame."""
    assert path in (checks.PATHS[host], *checks.ADDITIONAL.get(host, ()))

    def run(args: Argv, **_process_options: object) -> Completed:
        assert (
            args[args.index("--write-out") + 1]
            == r"\n%{response_code} %{content_type}\n%header{location}" + checks.CURL_PHASES
        )
        assert args[-1] == "https://" + host + path
        assert args[args.index("--resolve") + 1] == f"{host}:443:{FIXED_PEER}"
        assert not {
            "--location",
            "--insecure",
            "--cookie",
            "--data",
            "--request",
        } & set(args)
        return subprocess.CompletedProcess(args, 0, wire)

    stub_process(monkeypatch, checks, run)
    assert (path_verdict(host, path) == "matched") is ok


def test_real_curl_location_framing_with_and_without_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive real curl against a loopback redirect server for write-out framing.

    The options are spelled out in the fixture runner rather than absorbed: it
    asserts what the checker asks for, and exercises curl's actual write-out
    expansion on loopback, not external TLS.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    seen: list[str] = []

    class Redirect(BaseHTTPRequestHandler):
        """Loopback redirect target whose dispatch typeshed does not mark.

        BaseHTTPRequestHandler dispatches ``do_<METHOD>`` by name at runtime,
        so typeshed has no ``do_GET`` to mark; the handler contract still holds.
        """

        def do_GET(self) -> None:
            assert self.path == "/status/socrat"
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Content-Type", "text/html")
            if len(seen) == 1:
                self.send_header("Location", "/")
            self.end_headers()
            self.wfile.write(b"policy body\n302 text/html\n/\n")

        @override
        def log_message(self, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server:
        t = Thread(target=server.serve_forever, daemon=True)
        t.start()

        def run(
            args: Argv, *, timeout: int, capture_output: bool, check: bool
        ) -> subprocess.CompletedProcess[bytes]:
            """Assert the runner options with real curl against the loopback server."""
            assert timeout == CHECK_TIMEOUT_SECONDS
            assert capture_output
            assert not check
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
                capture_output=True,
                timeout=REAL_CURL_TIMEOUT_SECONDS,
                check=False,
            )

        monkeypatch.setattr(
            checks,
            "subprocess",
            SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
        )
        try:
            assert [path_verdict(checks.STATUS, "/status/socrat") for _ in range(2)] == [
                "matched",
                "unexpected-status-location",
            ]
        finally:
            server.shutdown()
            t.join(3)
    assert seen == ["/status/socrat"] * 2


def test_status_policy_paths_are_disjoint_and_fully_classified() -> None:
    redirects = set(checks.STATUS_REDIRECTS)
    nonredirects = {
        (checks.STATUS, checks.PATHS[checks.STATUS]),
        (checks.STATUS, checks.STATUS_DENIED),
    }
    assert redirects == {(checks.STATUS, "/status/socrat"), (checks.KUMA, "/")}
    assert len(nonredirects) == STATUS_ROUTE_COUNT
    assert redirects.isdisjoint(nonredirects)
    assert redirects | nonredirects == {
        (host, path)
        for host in (checks.STATUS, checks.KUMA)
        for path in (checks.PATHS[host], *checks.ADDITIONAL.get(host, ()))
    }


@pytest.mark.parametrize(
    ("host", "path", "response", "ok"),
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
def test_extra_public_read_contracts(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    path: str,
    response: bytes,
    *,
    ok: bool,
) -> None:
    assert path in (checks.PATHS[host], *checks.ADDITIONAL.get(host, ()))

    def run(args: Argv, **_process_options: object) -> Completed:
        """Reply with a fixed wire frame, ignoring the checker's process options."""
        return subprocess.CompletedProcess(args, 0, response)

    stub_process(monkeypatch, checks, run)
    assert (path_verdict(host, path) == "matched") is ok


@pytest.mark.parametrize(
    ("suffix", "matched"),
    [
        (b"206 image/png\nbytes 0-31/121274", True),
        (b"200 image/png\nbytes 0-31/121274", False),
        (b"206 image/png\nbytes 1-32/121274", False),
    ],
)
def test_reader_requires_exact_partial_content(
    monkeypatch: pytest.MonkeyPatch, suffix: bytes, *, matched: bool
) -> None:
    prefix = bytes(range(32))
    monkeypatch.setattr(checks, "PREFIX_SHA", hashlib.sha256(prefix).hexdigest())

    def run(args: Argv, **_process_options: object) -> Completed:
        assert "%header{content-range}" in args[args.index("--write-out") + 1]
        assert args[args.index("--range") + 1] == "0-31"
        return SimpleNamespace(stdout=prefix + b"\n" + suffix, returncode=0)

    monkeypatch.setattr(checks.subprocess, "run", run)
    for host in checks.PUBLIC_READERS:
        assert (checks.probe_path(host, "192.0.2.1", checks.PUBLIC_PNG) == "matched") is matched


def test_native_login_validates_host_binding_and_pkce() -> None:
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
    ("status", "expected"),
    [
        (b"502 text/plain", "unexpected-login-http-502"),
        (b"302 ", "unexpected-login-contract"),
        (b"malformed", "invalid-response"),
    ],
)
def test_login_diagnostic_never_echoes_redirect_or_body(
    monkeypatch: pytest.MonkeyPatch, status: bytes, expected: Verdict
) -> None:
    frame = b"private fixture body\n" + status + b"\nhttps://wrong.invalid/?state=private"

    def run(args: Argv, **_process_options: object) -> Completed:
        assert "%header{location}" in args[args.index("--write-out") + 1]
        assert "--location" not in args
        assert "-L" not in args
        return SimpleNamespace(stdout=frame, returncode=0)

    monkeypatch.setattr(checks.subprocess, "run", run)
    for host, path in [(checks.SPI, "/login"), (checks.BOT, "/")]:
        assert checks.probe_path(host, "192.0.2.1", path) == expected


@pytest.mark.parametrize(
    ("frame", "verdict"),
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
def test_timeout_milestones_never_emit_remote_text(frame: bytes, verdict: Verdict) -> None:
    assert checks.timeout_phase(b"wire-phase " + frame) == verdict


@pytest.mark.parametrize(
    ("answers", "expected", "count"),
    [
        ([[]], "not-exclusive", 0),
        ([["192.0.2.1", "::1"]], "not-exclusive", 0),
        ([["192.0.2.1"], ["192.0.2.2"]], "dns-not-confirmed-after-https", 1),
        ([["192.0.2.1"], ["192.0.2.1"]], "client-contract-matched", 1),
    ],
)
def test_survivor_client_never_follows_mixed_or_stale_dns(
    monkeypatch: pytest.MonkeyPatch,
    answers: list[list[str]],
    expected: str,
    count: int,
) -> None:
    from ci.quality import public_survivor_client as client

    it = iter(answers)
    calls: list[tuple[str, str]] = []

    def fake_getaddrinfo(
        *_args: object, **_kwargs: object
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [(0, 0, 0, "", (ip, 443)) for ip in next(it)]

    def fake_check(host: str, ip: str) -> str:
        calls.append((host, ip))
        return "matched"

    monkeypatch.setattr(client.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(client, "check", fake_check)
    assert client.sample("example.invalid", "192.0.2.1") == expected
    assert calls == [("example.invalid", "192.0.2.1")] * count


def test_openhands_transport_failure_does_not_report_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ci.quality import openhands_public_auth as probe

    def timeout(args: Argv, **_process_options: object) -> Completed:
        return subprocess.CompletedProcess(args, 28, b"sensitive redirect", b"sensitive error")

    monkeypatch.setattr(subprocess, "run", timeout)
    assert probe.check(FIXED_PEER) == "first-redirect-request-timeout"
