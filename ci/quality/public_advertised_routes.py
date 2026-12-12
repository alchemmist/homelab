"""Bracket anonymous HTTPS route checks with independent public DNS reads.

This is an observer, not a DNS writer, a geographic outage test or a VPN probe. Connect
only to the configured entrance addresses, never to a destination learned from
a DNS answer. Unknown IPv4/IPv6 evidence is reported without following it.
The verdict vocabulary is a closed set: every branch of ``probe_path`` and
``verdict`` returns one of its strings, and the caller only ever compares them.
"""

import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple, cast
from urllib.parse import parse_qsl, urlsplit

import yaml

from ci.quality import openhands_public_auth, syncthing_browser_wire
from ci.quality.public_dns_snapshot import agreed_answer, observe, questions
from ci.quality.public_web_catalog import CATALOG

__all__ = ["Verdict", "check", "native_login", "probe_path", "subprocess", "timeout_phase"]


Verdict = str
DnsAnswers = dict[str, list[str] | None]
DnsObservation = Mapping[str, DnsAnswers]
RouteVerdicts = Mapping[str, Verdict]

REMARK = "remark42.alchemmist.xyz"
REMARK_EMBED_SHA256 = "dfe16bead0dfeff7b2cefb0a0ba874c2a51b995737aec0abd2eac4e844934581"
BLOG = "www.alchemmist.xyz"
VENICE = "venice.socrat.alchemmist.xyz"
MONORI = "monori.alchemmist.xyz"
WIKI = "wiki.socrat.alchemmist.xyz"
ARGO = "argocd.socrat.alchemmist.xyz"
HARBOR = "harbor.socrat.alchemmist.xyz"
STATUS = "status.alchemmist.xyz"
KUMA = "kuma.socrat.alchemmist.xyz"
STATUS_REDIRECTS = {
    (STATUS, "/status/socrat"): b"/",
    (KUMA, "/"): b"https://status.alchemmist.xyz/",
}
STATUS_DENIED = "/closed-policy-check"
PR_AGENT = "pr-agent.socrat.alchemmist.xyz"
PR_AGENT_ABSENT = "/closed-probe-does-not-exist"
WISHLIST = "wishlist.alchemmist.xyz"
WISHLIST_MISSING = "/static/ingress-witness-absent.css"
WISHLIST_CSS_SHA256 = "fa73257adb71564865f5c71abaad4d5612cacbbf094c11e7382a44f39cd351f4"
UMAMI = "umami.alchemmist.xyz"
UMAMI_SCRIPT = "654f12c7548be726eba5b71d5ef8bffc2a41a39a0053e2a49a847869ccd7ac3f"
LMS = "lms.alchemmist.xyz"
N8N = "n8n.socrat.alchemmist.xyz"
IMG = "img.alchemmist.xyz"
RANCHER = "rancher.socrat.alchemmist.xyz"
GRAFANA = "grafana.socrat.alchemmist.xyz"
WEBUI = "chat.alchemmist.xyz"
WEBUI_ALIAS = "llm.socrat.alchemmist.xyz"
IDP = "auth.socrat.alchemmist.xyz"
DISCOVERY = "/application/o/monori/.well-known/openid-configuration"
OIDC_BASE = "https://auth.socrat.alchemmist.xyz/application/o/"
SEARCH = "search.socrat.alchemmist.xyz"
SPI = "spi.socrat.alchemmist.xyz"
BOT = "bot.socrat.alchemmist.xyz"
MCP = "grafana-mcp.socrat.alchemmist.xyz"
EVIDENCE = "spi-evidence.socrat.alchemmist.xyz"
EVIDENCE_PATH = "/spi/v1/" + "a" * 64 + "/" + "b" * 64 + "/manifest.json"
PUBLIC_READERS = ("socrat.alchemmist.xyz", "rustfs.socrat.alchemmist.xyz")
PUBLIC_PNG = "/public/wiki/rancher-secrets/type-fbebfdb07632.png"
PREFIX_SHA = "0b7ae716303b389a097be093161e9a650776aac4cad6663ec1105258ca21029d"
NETBIRD = "netbird.socrat.alchemmist.xyz"
MODELS = ("llm.alchemmist.xyz", "litellm.socrat.alchemmist.xyz")
MODEL_DENIAL = {
    "error": {
        "message": "Authentication Error, No api key passed in.",
        "type": "auth_error",
        "param": "None",
        "code": "401",
    }
}
ROOT_TITLES = {
    BLOG: b"<title>Personal blog of Anton Grishin</title>",
    "alchemmist.xyz": b"<title>Personal blog of Anton Grishin</title>",
    "cats.alchemmist.xyz": b"<title>Funny cats</title>",
    "fq.alchemmist.xyz": b"<title>FQ</title>",
}
JSON_FIELDS = {
    (NETBIRD, "/api/users"): (b"401", {"message": "no valid authentication provided", "code": 401}),
    **{(h, "/v1/models"): (b"401", MODEL_DENIAL) for h in MODELS},
    (IDP, DISCOVERY): (
        b"200",
        {
            "issuer": OIDC_BASE + "monori/",
            "jwks_uri": OIDC_BASE + "monori/jwks/",
            "authorization_endpoint": OIDC_BASE + "authorize/",
            "token_endpoint": OIDC_BASE + "token/",
        },
    ),
    (WEBUI_ALIAS, "/health"): (b"200", {"status": True}),
    (WEBUI_ALIAS, "/api/models"): (b"401", {"detail": "Not authenticated"}),
    (N8N, "/healthz"): (b"200", {"status": "ok"}),
    (N8N, "/rest/workflows"): (b"401", {"status": "error", "message": "Unauthorized"}),
    (RANCHER, "/v3/clusters"): (
        b"401",
        {"type": "error", "status": "401", "message": "Unauthorized 401: must authenticate"},
    ),
    (GRAFANA, "/api/health"): (b"200", {"database": "ok"}),
    (GRAFANA, "/api/user"): (b"401", {"messageId": "auth.unauthorized", "statusCode": 401}),
    (WEBUI, "/health"): (b"200", {"status": True}),
    (WEBUI, "/api/models"): (b"401", {"detail": "Not authenticated"}),
}
KOSM_PILOT = {
    "kosm.apps.socrat.alchemmist.xyz": "/healthz",
    "canary.apps.socrat.alchemmist.xyz": "/healthz",
    "hello.apps.socrat.alchemmist.xyz": "/",
}
KOSM_RESPONSES = {
    ("kosm.apps.socrat.alchemmist.xyz", "/healthz"): (b"204", b"", b""),
    ("canary.apps.socrat.alchemmist.xyz", "/healthz"): (b"204", b"", b""),
    ("hello.apps.socrat.alchemmist.xyz", "/"): (b"200", b"text/html", b"Hello world"),
}

KOSM_PILOT = {
    "kosm.apps.socrat.alchemmist.xyz": "/healthz",
    "canary.apps.socrat.alchemmist.xyz": "/healthz",
    "hello.apps.socrat.alchemmist.xyz": "/",
}
KOSM_RESPONSES = {
    ("kosm.apps.socrat.alchemmist.xyz", "/healthz"): (b"204", b"", b""),
    ("canary.apps.socrat.alchemmist.xyz", "/healthz"): (b"204", b"", b""),
    ("hello.apps.socrat.alchemmist.xyz", "/"): (b"200", b"text/html", b"Hello world"),
}
PATHS = {
    syncthing_browser_wire.HOST: "/",
    SPI: "/",
    BOT: "/",
    MCP: "/mcp",
    EVIDENCE: EVIDENCE_PATH,
    **dict.fromkeys(PUBLIC_READERS, PUBLIC_PNG),
    **dict.fromkeys(MODELS, "/v1/models"),
    NETBIRD: "/api/users",
    N8N: "/healthz",
    IMG: "/healthz",
    RANCHER: "/ping",
    GRAFANA: "/api/health",
    WEBUI: "/health",
    LMS: "/api/me",
    UMAMI: "/api/websites",
    WISHLIST: "/static/style.css",
    PR_AGENT: "/",
    STATUS: "/api/v1/config",
    KUMA: "/",
    openhands_public_auth.HOST: "/",
    **dict.fromkeys(ROOT_TITLES, "/"),
    SEARCH: "/healthz",
    IDP: DISCOVERY,
    WEBUI_ALIAS: "/health",
    VENICE: "/v1/models",
    REMARK: "/api/v1/user",
    MONORI: "/api/auth/me",
    WIKI: "/api/auth/me",
    ARGO: "/api/v1/applications",
    HARBOR: "/v2/",
}
MONORI_MODE = "/api/auth/oidc/status"
ADDITIONAL = {
    syncthing_browser_wire.HOST: ("/sync/", *syncthing_browser_wire.REST_PATHS),
    SPI: ("/login",),
    WEBUI_ALIAS: ("/api/models",),
    N8N: ("/rest/workflows",),
    RANCHER: ("/v3/clusters",),
    GRAFANA: ("/api/user",),
    WEBUI: ("/api/models",),
    UMAMI: ("/api/heartbeat", "/script.js"),
    LMS: ("/",),
    WISHLIST: (WISHLIST_MISSING,),
    PR_AGENT: (PR_AGENT_ABSENT,),
    STATUS: ("/status/socrat", STATUS_DENIED),
    MONORI: (MONORI_MODE,),
    ARGO: ("/api/version",),
    HARBOR: ("/v2", "/api/v2.0/ping"),
    REMARK: ("/ping", "/web/embed.js"),
}
CHALLENGE = (
    b'Bearer realm="https://harbor.socrat.alchemmist.xyz/service/token",service="harbor-registry"'
)
DENIALS = {
    LMS: "Authentication required",
    VENICE: "Missing bearer token",
    MONORI: "Not authenticated",
}
LIMIT = 131072
CURL_TIMEOUT_STATUS = 28
WISHLIST_CSS_LENGTH = 23325
EXPECTED_FAMILIES = ("A", "AAAA")
DNS_PROTOCOLS = ("udp", "tcp")
EXPECTED_SITES = {"home", "nl", "moscow"}
ENTRANCE_WORKERS = 3


def unique_fields(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    """Return JSON object members, rejecting a body that repeats a field name.

    A repeated key would let a peer put a matching value last and hide a
    different one, so the shape itself is treated as ambiguous.
    """
    data = dict(pairs)
    if len(data) != len(pairs):
        msg = "ambiguous JSON fields"
        raise ValueError(msg)
    return data


def check(host: str, ip: str) -> Verdict:
    """Probe every reviewed path of ``host`` through entrance ``ip``.

    Returns the first non-matching verdict, so a host is only "matched" when
    each of its paths answered exactly as reviewed.
    """
    if host == openhands_public_auth.HOST:
        return openhands_public_auth.check(ip)
    primary = KOSM_PILOT[host] if host in KOSM_PILOT else PATHS[host]
    for path in (primary, *ADDITIONAL.get(host, ())):
        outcome = probe_path(host, ip, path)
        if outcome != "matched":
            return outcome
    return "matched"


def native_login(host: str, location: bytes) -> bool:
    """Return whether a login redirect is the reviewed native OIDC handshake."""
    try:
        raw = location.decode("ascii")
        if len(raw) > MAX_LOCATION_BYTES or not raw.isprintable() or " " in raw:
            return False
        u = urlsplit(raw)
        pairs = parse_qsl(u.query, strict_parsing=True, keep_blank_values=True, max_num_fields=8)
        q = dict(pairs)
        fixed = {
            "client_id": {SPI: "socrat-spi-triage", BOT: "socrat-bot"}[host],
            "redirect_uri": "https://" + host + "/oauth/callback",
            "scope": "openid groups",
            "response_type": "code",
            "code_challenge_method": "S256",
        }
        return (
            (u.scheme, u.netloc, u.path, u.fragment)
            == ("https", IDP, "/application/o/authorize/", "")
            and len(q) == len(pairs) == LOGIN_QUERY_FIELDS
            and all(q.get(k) == v for k, v in fixed.items())
            and all(q.get(k) for k in ("state", "nonce"))
            and bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", q.get("code_challenge", "")))
        )
    except (UnicodeError, ValueError, KeyError):
        return False


MAX_LOCATION_BYTES = 4096
LOGIN_QUERY_FIELDS = 8


CURL_PHASES = (
    "%{stderr}wire-phase %{time_connect} %{time_appconnect} %{time_starttransfer} %{size_download}"
)


def timeout_phase(frame: object) -> str:
    """Classify a curl timeout from its wire-phase timing frame.

    The wire-phase frame arrives on a separate stream: application bodies and
    redirect headers stay in their original frame.
    """
    m = (
        re.fullmatch(
            rb"wire-phase ([0-9]{1,3}\.[0-9]{6}) ([0-9]{1,3}\.[0-9]{6}) "
            rb"([0-9]{1,3}\.[0-9]{6}) ([0-9]{1,12})",
            frame,
        )
        if isinstance(frame, bytes)
        else None
    )
    if m is None:
        return "timeout"
    tcp, tls, first = map(float, m.groups()[:3])
    count = int(m[4])
    if not (tcp and tls and first) and count:
        return "timeout"
    if not tcp:
        return "timeout-before-tcp" if not tls and not first else "timeout"
    if not tls:
        return "timeout-before-tls" if not first else "timeout"
    if not first:
        return "timeout-before-response"
    return "timeout-after-body-start" if count else "timeout-after-first-byte"


CURL_TIMEOUT_EXIT = 28
CURL_FAILURES = {
    7: "connect-failed",
    35: "tls-handshake-failed",
    60: "tls-verification-failed",
    63: "oversize",
}


class WireMode(NamedTuple):
    """Wire-failure correlation mode read from the runner environment.

    ``full`` pins the catalog-wide diagnostic, ``correlate`` also covers the
    reviewed nl/moscow sweeps, and both only run on a github-hosted runner.
    """

    full: bool
    correlate: bool
    site: str | None


def _wire_correlation() -> WireMode:
    """Read the wire-failure correlation mode from the runner environment."""
    site = os.environ.get("SITE")
    runner = os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    full = os.environ.get("FULL_WIRE_CORRELATE") == "1" and runner
    correlate = bool(full or (site in {"nl", "moscow"} and runner))
    return WireMode(full, correlate, site)


def _wire_failure(mode: WireMode, host: str, ip: str, code: int, frame: bytes) -> Verdict:
    """Classify a curl failure, emitting the reviewed source-port correlation.

    The correlation line names only the reviewed sweep, the pinned local source
    port and the curl exit code; remote text is never echoed.
    """
    phase = frame
    if mode.correlate:
        phase, _, port = frame.partition(b" local-port=")
        if re.fullmatch(rb"[0-9]{1,5}", port):
            if mode.full:
                print(
                    f"catalog-wire-failure host={host} peer={ip} source={int(port)} curl={code}",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                print(
                    f"{mode.site}-wire-failure host={host} source={int(port)} curl={code}",
                    flush=True,
                )
    if code == CURL_TIMEOUT_EXIT:
        return timeout_phase(phase)
    return CURL_FAILURES.get(code, "transfer-failed")


def _probe_argv(host: str, ip: str, path: str, *, correlate: bool) -> list[str]:
    """Assemble the reviewed curl sweep for one host path through one entrance.

    Connects only to the reviewed address (``--resolve``, never DNS), follows no
    redirect, and never sends a cookie, credential, or request body.
    """
    registry = host == HARBOR and path == "/v2/"
    login = host == LMS and path == "/"
    status_policy = host in (STATUS, KUMA)
    return [
        "curl",
        "--disable",
        "--noproxy",
        "*",
        "--silent",
        "--proto",
        "=https",
        "--connect-timeout",
        "4",
        "--max-time",
        "7",
        "--max-filesize",
        str(512 if host in PUBLIC_READERS else LIMIT),
        *(["--range", "0-31"] if host in PUBLIC_READERS else []),
        "--resolve",
        f"{host}:443:{ip}",
        *(
            ["--local-port", "48961"]
            if os.environ.get("SITE") == "moscow"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and (host, ip, path) == ("alchemmist.xyz", "91.189.82.238", "/")
            else []
        ),
        "--header",
        "Accept-Encoding: identity",
        "--write-out",
        "\\n%{response_code} %{content_type}"
        + ("\\n%header{content-range}" if host in PUBLIC_READERS else "")
        + ("\\n%header{www-authenticate}" if registry or host == MCP else "")
        + (
            "\\n%header{location}"
            if status_policy or login or host in (SPI, BOT, EVIDENCE, syncthing_browser_wire.HOST)
            else ""
        )
        + CURL_PHASES
        + (" local-port=%{local_port}" if correlate else ""),
        f"https://{host}{path}",
    ]


def _syncthing_verdict(path: str, output: bytes) -> Verdict:
    """Grade the Syncthing GUI frame: login redirect or anonymous denial only."""
    frame, sep, location = output.rpartition(b"\n")
    body, meta_sep, meta = frame.rpartition(b"\n")
    if not (sep and meta_sep):
        return "invalid-response"
    if path in syncthing_browser_wire.GUI_PATHS:
        try:
            ok = meta.startswith(b"302 ") and syncthing_browser_wire.valid_login(
                location.decode("ascii")
            )
        except ValueError:
            ok = False
    else:
        ok = (meta, body, location) == (b"401 application/json", b"{}", b"")
    return "matched" if ok else "unexpected-application-response"


def _gateway_verdict(host: str, path: str, output: bytes) -> Verdict:
    """Grade the SPI, bot, evidence and MCP anonymous gateway responses.

    A login redirect is accepted only when it is the reviewed native OIDC
    handshake, so an HTTP failure and an invalid OIDC response stay distinct
    follow-ups and Location and state are never emitted.
    """
    trimmed, sep, header = output.rpartition(b"\n")
    body, frame, meta = trimmed.rpartition(b"\n")
    if not sep or not frame:
        return "invalid-response"
    if host == MCP:
        ok = (meta, header, body) == (
            b"401 text/plain; charset=utf-8",
            b"Bearer",
            b"unauthorized: missing bearer token\n",
        )
    elif host == EVIDENCE:
        ok = (
            meta.startswith(b"308 ")
            and header == ("https://rustfs.socrat.alchemmist.xyz" + EVIDENCE_PATH).encode()
        )
    elif host == SPI and path == "/":
        ok = meta.startswith(b"302 ") and header == b"/login"
    else:
        status, space, _mime = meta.partition(b" ")
        if not space or not re.fullmatch(rb"[1-5][0-9]{2}", status):
            return "invalid-response"
        if status != b"302":
            return "unexpected-login-http-" + status.decode("ascii")
        return "matched" if native_login(host, header) else "unexpected-login-contract"
    return "matched" if ok else "unexpected-application-response"


def _policy_headers(host: str, path: str, data: bytes) -> tuple[bytes, Verdict | None]:
    """Peel the trailing policy headers the sweep asked curl to write out."""
    registry = host == HARBOR and path == "/v2/"
    login = host == LMS and path == "/"
    status_policy = host in (STATUS, KUMA)
    if host in PUBLIC_READERS:
        data, sep, span = data.rpartition(b"\n")
        if sep and data.rpartition(b"\n")[2].startswith(b"404 "):
            return data, "public-object-not-found"
        if not sep or span != b"bytes 0-31/121274":
            return data, "unexpected-public-range"
    if login:
        data, sep, location = data.rpartition(b"\n")
        if not sep or location != b"/auth/login?next=%2F":
            return data, "unexpected-login-target"
    if registry:
        data, sep, challenge = data.rpartition(b"\n")
        if not sep or challenge != CHALLENGE:
            return data, "unexpected-registry-challenge"
    if status_policy:
        data, sep, location = data.rpartition(b"\n")
        if not sep or location != STATUS_REDIRECTS.get((host, path), b""):
            return data, "unexpected-status-location"
    return data, None


def _json_fields_verdict(host: str, path: str, code: bytes, mime: bytes, body: bytes) -> Verdict:
    """Compare one pinned JSON document, refusing repeated field names."""
    expected_code, fields = JSON_FIELDS[host, path]
    if code != expected_code or mime != b"application/json":
        return "unexpected-application-response"
    try:
        data = json.loads(body, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return "unexpected-application-response"
    matched = isinstance(data, dict) and all(
        type(data.get(key)) is type(value) and data[key] == value
        for key, value in cast("Mapping[str, object]", fields).items()
    )
    return "matched" if matched else "unexpected-application-response"


def _wishlist_verdict(path: str, code: bytes, mime: bytes, body: bytes) -> Verdict:
    """Grade the wishlist stylesheet bytes and the pinned missing-file denial."""
    if path == PATHS[WISHLIST] and (
        code,
        mime,
        len(body),
        hashlib.sha256(body).hexdigest(),
    ) == (b"200", b"text/css", WISHLIST_CSS_LENGTH, WISHLIST_CSS_SHA256):
        return "matched"
    if path == WISHLIST_MISSING and (code, mime, body) == (
        b"404",
        b"application/json",
        b'{"detail":"Not Found"}',
    ):
        return "matched"
    return "unexpected-static-response"


def _remark_verdict(path: str, code: bytes, mime: bytes, body: bytes) -> Verdict | None:
    """Grade the Remark42 public endpoints against the pinned embed digest."""
    if (path, code, mime, body) in (
        ("/ping", b"200", b"text/plain", b"pong"),
        ("/api/v1/user", b"401", b"text/plain", b"Unauthorized\n"),
    ):
        return "matched"
    if (
        path == "/web/embed.js"
        and code == b"200"
        and mime == b"text/javascript"
        and hashlib.sha256(body).hexdigest() == REMARK_EMBED_SHA256
    ):
        return "matched"
    return "unexpected-application-response"


def _harbor_verdict(path: str, mime: bytes, body: bytes) -> Verdict | None:
    """Grade the reviewed Harbor console and registry ping reads."""
    if path == "/v2" and mime == b"text/html" and b"<title>Harbor</title>" in body:
        return "matched"
    if path == "/api/v2.0/ping" and mime == b"text/plain" and body == b"Pong":
        return "matched"
    return "unexpected-application-response"


def _first_families_verdict(
    host: str, path: str, code: bytes, mime: bytes, body: bytes
) -> Verdict | None:
    """Classify the login, search and wishlist contract families, if any."""
    if (host, path) in JSON_FIELDS:
        return _json_fields_verdict(host, path, code, mime, body)
    if host == LMS and path == "/":
        return "matched" if code == b"303" else "unexpected-login-status"
    if host == SEARCH:
        return (
            "matched"
            if (code, mime, body) == (b"200", b"text/plain", b"OK")
            else "unexpected-application-response"
        )
    if host == WISHLIST:
        return _wishlist_verdict(path, code, mime, body)
    return None


def _umami_script_verdict(path: str, code: bytes, mime: bytes, body: bytes) -> Verdict | None:
    """Match the pinned umami script.js digest."""
    if not (
        path == "/script.js"
        and code == b"200"
        and mime == b"application/javascript"
        and hashlib.sha256(body).hexdigest() == UMAMI_SCRIPT
    ):
        return None
    return "matched"


def _status_static_verdict(host: str, path: str, code: bytes, mime: bytes) -> Verdict | None:
    """Match the reviewed status-page redirect and anonymous-denial stages."""
    if (host, path) in STATUS_REDIRECTS:
        return "matched" if (code, mime) == (b"302", b"text/html") else "unexpected-status-redirect"
    if host == STATUS and path == STATUS_DENIED and code == b"404" and mime == b"text/html":
        return "matched"
    return None


def _kosm_pilot_verdict(
    host: str, path: str, code: bytes, mime: bytes, body: bytes
) -> Verdict | None:
    """Grade the reviewed Kosm pilot health and hello responses."""
    if host not in KOSM_PILOT:
        return None
    expected = KOSM_RESPONSES.get((host, path))
    return "matched" if (code, mime, body) == expected else "unexpected-application-response"


def _second_families_verdict(
    host: str, path: str, code: bytes, mime: bytes, body: bytes
) -> Verdict | None:
    """Classify the Kosm, status, remark, root, umami and Harbor families."""
    family_verdict = _kosm_pilot_verdict(host, path, code, mime, body) or _status_static_verdict(
        host, path, code, mime
    )
    if family_verdict is not None:
        return family_verdict
    if host == REMARK:
        return _remark_verdict(path, code, mime, body)
    if (
        host in ROOT_TITLES
        and code == b"200"
        and mime == b"text/html"
        and ROOT_TITLES[host] in body
    ):
        return "matched"
    if host == UMAMI:
        return _umami_script_verdict(path, code, mime, body)
    if host == HARBOR and code == b"200":
        return _harbor_verdict(path, mime, body)
    return None


def _status_json_verdict(host: str, path: str, code: bytes, data: object) -> Verdict | None:
    """Match the anonymous status page announcements document."""
    if not (
        host == STATUS
        and path == PATHS[STATUS]
        and code == b"200"
        and isinstance(data, dict)
        and set(data) == {"announcements", "authenticated", "oidc"}
        and isinstance(data["announcements"], list)
        and data["authenticated"] is True
        and data["oidc"] is False
    ):
        return None
    return "matched"


def _umami_json_verdict(host: str, path: str, code: bytes, data: object) -> Verdict | None:
    """Match the umami heartbeat and the reviewed unauthorized denial."""
    if host != UMAMI or not isinstance(data, dict):
        return None
    if path == "/api/heartbeat" and code == b"200" and set(data) == {"ok"} and data["ok"] is True:
        return "matched"
    if (
        path == "/api/websites"
        and code == b"401"
        and data == {"error": {"message": "Unauthorized", "code": "unauthorized", "status": 401}}
        and type(data["error"]["status"]) is int
    ):
        return "matched"
    return None


def _pr_agent_json_verdict(host: str, path: str, code: bytes, data: object) -> Verdict | None:
    """Match the PR agent health read and the pinned absent-path denial."""
    if host == PR_AGENT and (path, code, data) in (
        ("/", b"200", {"status": "ok"}),
        (PR_AGENT_ABSENT, b"404", {"detail": "Not Found"}),
    ):
        return "matched"
    return None


def _argo_json_verdict(host: str, path: str, code: bytes, data: object) -> Verdict | None:
    """Match the Argo version read and the reviewed unauthenticated denial."""
    if host != ARGO or not isinstance(data, dict):
        return None
    if (
        path == "/api/version"
        and code == b"200"
        and isinstance(data.get("Version"), str)
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.+-]+)?", data["Version"])
    ):
        return "matched"
    if (
        path == PATHS[ARGO]
        and code == b"401"
        and data
        == {
            "error": "no session information",
            "message": "no session information",
            "code": 16,
        }
        and type(data["code"]) is int
    ):
        return "matched"
    return None


def _registry_json_verdict(code: bytes, data: object, *, registry: bool) -> Verdict | None:
    """Match the pinned registry unauthorized challenge document."""
    if not (
        registry
        and code == b"401"
        and isinstance(data, dict)
        and set(data) == {"errors"}
        and isinstance(data["errors"], list)
        and len(data["errors"]) == 1
        and isinstance(data["errors"][0], dict)
        and data["errors"][0].get("code") == "UNAUTHORIZED"
        and set(data["errors"][0]) <= {"code", "message", "detail"}
        and isinstance(data["errors"][0].get("message", ""), str)
        and data["errors"][0].get("detail") is None
    ):
        return None
    return "matched"


def _monori_json_verdict(host: str, path: str, code: bytes, data: object) -> Verdict | None:
    """Match the reviewed Monori native-SSO mode document."""
    if not (
        host == MONORI
        and path == MONORI_MODE
        and code == b"200"
        and isinstance(data, dict)
        and set(data) == {"enabled", "ssoOnly"}
        and all(value is True for value in data.values())
    ):
        return None
    return "matched"


def _denials_json_verdict(host: str, path: str, code: bytes, data: object) -> Verdict | None:
    """Match one of the pinned anonymous denial documents."""
    if (
        host in DENIALS
        and path == PATHS[host]
        and code == b"401"
        and data == {"detail": DENIALS[host]}
    ):
        return "matched"
    return None


def _wiki_json_verdict(host: str, code: bytes, data: object) -> Verdict | None:
    """Match the wiki anonymous session state document."""
    if not (
        host == WIKI
        and code == b"200"
        and isinstance(data, dict)
        and all(
            data.get(key, True) is value
            for key, value in (("user", None), ("writable", False), ("bootstrap_required", False))
        )
    ):
        return None
    return "matched"


def _json_contracts_verdict(
    host: str, path: str, code: bytes, data: object, *, registry: bool
) -> Verdict:
    """Walk the reviewed JSON contract families in their audit order."""
    families = (
        _status_json_verdict(host, path, code, data),
        _umami_json_verdict(host, path, code, data),
        _pr_agent_json_verdict(host, path, code, data),
        _argo_json_verdict(host, path, code, data),
        _registry_json_verdict(code, data, registry=registry),
        _monori_json_verdict(host, path, code, data),
        _denials_json_verdict(host, path, code, data),
        _wiki_json_verdict(host, code, data),
    )
    if "matched" in families:
        return "matched"
    return "unexpected-application-response"


def _classify_frame(host: str, path: str, data: bytes, *, registry: bool) -> Verdict:
    """Split the frame into body and metadata and grade the pinned contracts.

    The verdict names the closest matching review so a reader can tell "not
    published here" from "answered something we did not review". The pinned
    answers are only public reads and anonymous denials: no webhook, OAuth
    callback or model invocation. The reviewed asset digests and the wishlist
    stylesheet size are baselines: version drift needs a fresh baseline.
    """
    body, marker, metadata = data.rpartition(b"\n")
    code, _, ct = metadata.partition(b" ")
    mime = ct.partition(b";")[0].lower().strip()
    if not marker or len(body) > LIMIT:
        return "invalid-response"
    if host in PUBLIC_READERS:
        matched = (code, mime, len(body), hashlib.sha256(body).hexdigest()) == (
            b"206",
            b"image/png",
            32,
            PREFIX_SHA,
        )
        return "matched" if matched else "unexpected-public-range"
    if host == IMG or (host == RANCHER and path == "/ping"):
        expected = (b"204", b"", b"") if host == IMG else (b"200", b"text/plain", b"pong")
        return "matched" if (code, mime, body) == expected else "unexpected-application-response"
    for family in (
        _first_families_verdict,
        _second_families_verdict,
    ):
        family_verdict = family(host, path, code, mime, body)
        if family_verdict is not None:
            return family_verdict
    if mime == b"application/json" and (
        host in DENIALS or host in (WIKI, ARGO, HARBOR, UMAMI, PR_AGENT, STATUS)
    ):
        return _json_gate_verdict(host, path, code, body, registry=registry)
    return "unexpected-application-response"


def _json_gate_verdict(
    host: str,
    path: str,
    code: bytes,
    body: bytes,
    *,
    registry: bool,
) -> Verdict:
    """Parse the framed JSON body and walk the pinned contract families.

    A repeated field name would let a peer put a matching value last and
    hide a different one, so an ambiguous or oversized body is refused
    without further inspection.
    """
    try:
        payload = json.loads(body, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return "unexpected-application-response"
    return _json_contracts_verdict(host, path, code, payload, registry=registry)


def probe_path(host: str, ip: str, path: str) -> Verdict:
    """Read one HTTPS path through fixed entrance ``ip`` and classify the answer.

    Connects only to the reviewed address (``--resolve``, never DNS), follows no
    redirect, and never sends a cookie, credential, or request body. The verdict
    names the closest matching review so a reader can tell "not published here"
    from "answered something we did not review". The pinned answers are only
    public reads and anonymous denials: no webhook, OAuth callback or model
    invocation. An HTTP failure and an invalid OIDC response require different
    follow-ups, and Location, cookies, state, nonce, client data and response
    bytes are never emitted. Curl exit code 28 means ``--max-time`` elapsed,
    which the LMS login probe is expected to.
    """
    mode = _wire_correlation()
    args = _probe_argv(host, ip, path, correlate=mode.correlate)
    try:
        r = subprocess.run(args, capture_output=True, timeout=9, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "client-failed"
    if r.returncode:
        return _wire_failure(mode, host, ip, r.returncode, r.stderr)
    output = r.stdout
    if host == syncthing_browser_wire.HOST:
        return _syncthing_verdict(path, output)
    if host in (SPI, BOT, EVIDENCE, MCP):
        return _gateway_verdict(host, path, output)
    stripped, policy_verdict = _policy_headers(host, path, output)
    if policy_verdict is not None:
        return policy_verdict
    return _classify_frame(host, path, stripped, registry=host == HARBOR and path == "/v2/")


def verdict(before: object, after: object, routes: RouteVerdicts) -> Verdict:
    """Compare two DNS reads of one name and grade the HTTPS verdicts they imply.

    Each DNS read maps family to the advertised addresses of one host, and
    ``routes`` keys every reviewed entrance address to its verdict. Every
    reviewed site is expected to advertise IPv4 only, with an empty AAAA set
    (each name is additionally observed over both UDP and TCP). A name is only
    "advertised-paths-matched" when both reads agree and every advertised
    address was verified.
    """
    if before != after:
        return "dns-changed"
    if not isinstance(before, dict) or not before.get("A") or before.get("AAAA") != []:
        return "dns-incomplete-or-unsupported"
    if not all(address in routes for address in before["A"]):
        return "outside-reviewed-entrances"
    if any(routes[address] != "matched" for address in before["A"]):
        return "advertised-path-not-verified"
    return "advertised-paths-matched"


def main() -> int:
    """Observe DNS around a full HTTPS sweep and report the combined verdict.

    The reviewed inventory is exactly the three entrance replicas, one worker
    per replica: the observer never parallelises beyond the entrances. Exits
    non-zero unless every reviewed path matched through every entrance and
    every name resolved to exactly those entrances on both reads.
    """
    catalog = yaml.safe_load(CATALOG.read_text())
    ips = {
        site: str(ipaddress.IPv4Address(row["publicIP"]))
        for site, row in catalog["replicas"].items()
    }
    if (
        set(ips) != EXPECTED_SITES
        or len(set(ips.values())) != len(EXPECTED_SITES)
        or set(PATHS) != set(questions(catalog))
    ):
        msg = "unreviewed inventory"
        raise ValueError(msg)
    with ThreadPoolExecutor(ENTRANCE_WORKERS) as pool:

        def dns() -> dict[str, DnsObservation]:
            return dict(pool.map(lambda site: observe(site, ips[site], list(PATHS)), ips))

        before = dns()
        addresses = list(ips.values())

        def probe(host: str) -> RouteVerdicts:
            """Read every entrance address for one host, binding ``host`` now."""
            return dict(
                zip(addresses, pool.map(lambda ip: check(host, ip), addresses), strict=True)
            )

        routes = {host: probe(host) for host in PATHS}
        after = dns()
    cases = {
        site: {
            host + "/" + proto: verdict(
                before[site][host + "/" + proto],
                after[site][host + "/" + proto],
                routes[host],
            )
            for host in PATHS
            for proto in DNS_PROTOCOLS
        }
        for site in ips
    }
    priority_dns = {
        site: {
            key: before[site][key] == after[site][key]
            and agreed_answer(
                after[site][key], after["home"][key.rsplit("/", 1)[0] + "/udp"], ips.values()
            )
            for key in cases[site]
        }
        for site in ips
    }
    direct_pass = all(
        outcome == "matched" for answers in routes.values() for outcome in answers.values()
    )
    target_pass = direct_pass and all(all(rows.values()) for rows in priority_dns.values())
    print(
        json.dumps(
            {
                "before": before,
                "https": routes,
                "after": after,
                "cases": cases,
                "priorityDNS": priority_dns,
                "allDirectMatched": direct_pass,
                "sampledTargetMatched": target_pass,
            },
            sort_keys=True,
        )
    )
    return int(not target_pass)


if __name__ == "__main__":
    raise SystemExit(main())
