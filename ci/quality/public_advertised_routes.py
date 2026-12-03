"""Bracket anonymous HTTPS route checks with independent public DNS reads.

This is an observer, not a DNS writer, a geographic outage test or a VPN probe. Connect
only to the configured entrance addresses, never to a destination learned from
a DNS answer. Unknown IPv4/IPv6 evidence is reported without following it.
"""

import hashlib
import ipaddress
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlsplit

import yaml

from ci.quality import openhands_public_auth
from ci.quality.public_dns_snapshot import observe, questions
from ci.quality.public_web_catalog import CATALOG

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
WISHLIST_CSS_SHA256 = "0517b21fbc2bb477daf4921857a00d5fa1668fe5d1a3b9845a63a3a57c453809"
UMAMI = "umami.alchemmist.xyz"
# Reviewed public asset bytes; version drift needs a fresh baseline.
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
SYNC_HEALTH = "/rest/noauth/health"
SYNC = "0.socrat.alchemmist.xyz"
GATEWAY = "1.socrat.alchemmist.xyz"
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
# Only public reads and anonymous denials. No webhook, OAuth callback or model invocation.
JSON_FIELDS = {
    (SYNC, SYNC_HEALTH): (b"200", {"status": "OK"}),
    (GATEWAY, SYNC_HEALTH): (
        b"410",
        {"error": "socrat-1 is gateway-only; no Syncthing device is enrolled here"},
    ),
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
PATHS = {
    SPI: "/",
    BOT: "/",
    MCP: "/mcp",
    EVIDENCE: EVIDENCE_PATH,
    **dict.fromkeys(PUBLIC_READERS, PUBLIC_PNG),
    **dict.fromkeys(MODELS, "/v1/models"),
    SYNC: SYNC_HEALTH,
    GATEWAY: SYNC_HEALTH,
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


def unique_fields(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        msg = "ambiguous JSON fields"
        raise ValueError(msg)
    return data


def check(host, ip):
    if host == openhands_public_auth.HOST:
        return openhands_public_auth.check(ip)
    for path in (PATHS[host], *ADDITIONAL.get(host, ())):
        outcome = _path(host, ip, path)
        if outcome != "matched":
            return outcome
    return "matched"


def native_login(host, location):
    try:
        raw = location.decode("ascii")
        if len(raw) > 4096 or not raw.isprintable() or " " in raw:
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
            and len(q) == len(pairs) == 8
            and all(q.get(k) == v for k, v in fixed.items())
            and all(q.get(k) for k in ("state", "nonce"))
            and bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", q.get("code_challenge", "")))
        )
    except (UnicodeError, ValueError, KeyError):
        return False


# Separate stream: application bodies and redirect headers stay in the original frame.
CURL_PHASES = (
    "%{stderr}wire-phase %{time_connect} %{time_appconnect} %{time_starttransfer} %{size_download}"
)


def timeout_phase(frame):
    if not isinstance(frame, bytes):
        return "timeout"
    m = re.fullmatch(
        rb"wire-phase ([0-9]{1,3}\.[0-9]{6}) ([0-9]{1,3}\.[0-9]{6}) ([0-9]{1,3}\.[0-9]{6}) ([0-9]{1,12})",
        frame,
    )
    if not m:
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


def _path(host, ip, path):
    url = f"https://{host}{path}"
    registry = host == HARBOR and path == "/v2/"
    login = host == LMS and path == "/"
    status_policy = host in (STATUS, KUMA)
    args = [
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
        "--header",
        "Accept-Encoding: identity",
        "--write-out",
        "\\n%{response_code} %{content_type}"
        + ("\\n%header{content-range}" if host in PUBLIC_READERS else "")
        + ("\\n%header{www-authenticate}" if registry or host == MCP else "")
        + ("\\n%header{location}" if status_policy or login or host in (SPI, BOT, EVIDENCE) else "")
        + CURL_PHASES,
        url,
    ]
    try:
        r = subprocess.run(args, capture_output=True, timeout=9, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "client-failed"
    if r.returncode:
        return {
            7: "connect-failed",
            28: timeout_phase(getattr(r, "stderr", None)),
            35: "tls-handshake-failed",
            60: "tls-verification-failed",
            63: "oversize",
        }.get(r.returncode, "transfer-failed")
    output = r.stdout
    if host in (SPI, BOT, EVIDENCE, MCP):
        output, sep, header = output.rpartition(b"\n")
        body, frame, meta = output.rpartition(b"\n")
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
            # An HTTP failure and an invalid OIDC response require different follow-ups.
            # Never emit Location, cookies, state, nonce, client data or response bytes.
            status, space, _mime = meta.partition(b" ")
            if not space or not re.fullmatch(rb"[1-5][0-9]{2}", status):
                return "invalid-response"
            if status != b"302":
                return "unexpected-login-http-" + status.decode("ascii")
            return "matched" if native_login(host, header) else "unexpected-login-contract"
        return "matched" if ok else "unexpected-application-response"
    if host in PUBLIC_READERS:
        output, sep, span = output.rpartition(b"\n")
        if sep and output.rpartition(b"\n")[2].startswith(b"404 "):
            return "public-object-not-found"
        if not sep or span != b"bytes 0-31/121274":
            return "unexpected-public-range"
    if login:
        output, sep, location = output.rpartition(b"\n")
        if not sep or location != b"/auth/login?next=%2F":
            return "unexpected-login-target"
    if registry:
        output, sep, challenge = output.rpartition(b"\n")
        if not sep or challenge != CHALLENGE:
            return "unexpected-registry-challenge"
    if status_policy:
        output, sep, location = output.rpartition(b"\n")
        if not sep or location != STATUS_REDIRECTS.get((host, path), b""):
            return "unexpected-status-location"
    body, marker, metadata = output.rpartition(b"\n")
    code, _, ct = metadata.partition(b" ")
    mime = ct.partition(b";")[0].lower().strip()
    if not marker or len(body) > LIMIT:
        return "invalid-response"
    if host in PUBLIC_READERS:
        if (code, mime, len(body), hashlib.sha256(body).hexdigest()) == (
            b"206",
            b"image/png",
            32,
            PREFIX_SHA,
        ):
            return "matched"
        return "unexpected-public-range"
    if host == IMG or (host == RANCHER and path == "/ping"):
        expected = (b"204", b"", b"") if host == IMG else (b"200", b"text/plain", b"pong")
        return "matched" if (code, mime, body) == expected else "unexpected-application-response"
    if (host, path) in JSON_FIELDS:
        expected_code, fields = JSON_FIELDS[host, path]
        if code == expected_code and mime == b"application/json":
            try:
                data = json.loads(body, object_pairs_hook=unique_fields)
                if isinstance(data, dict) and all(
                    type(data.get(k)) is type(v) and data[k] == v for k, v in fields.items()
                ):
                    return "matched"
            except (ValueError, RecursionError):
                pass
        return "unexpected-application-response"
    if login:
        return "matched" if code == b"303" else "unexpected-login-status"
    if host == SEARCH:
        return (
            "matched"
            if (code, mime, body) == (b"200", b"text/plain", b"OK")
            else "unexpected-application-response"
        )
    if host == WISHLIST:
        if path == PATHS[WISHLIST] and (
            code,
            mime,
            len(body),
            hashlib.sha256(body).hexdigest(),
        ) == (b"200", b"text/css", 17556, WISHLIST_CSS_SHA256):
            return "matched"
        if path == WISHLIST_MISSING and (code, mime, body) == (
            b"404",
            b"application/json",
            b'{"detail":"Not Found"}',
        ):
            return "matched"
        return "unexpected-static-response"
    if (host, path) in STATUS_REDIRECTS:
        return "matched" if (code, mime) == (b"302", b"text/html") else "unexpected-status-redirect"
    if host == STATUS and path == STATUS_DENIED and code == b"404" and mime == b"text/html":
        return "matched"
    if host == REMARK:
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
    if (
        host in ROOT_TITLES
        and code == b"200"
        and mime == b"text/html"
        and ROOT_TITLES[host] in body
    ):
        return "matched"
    if (
        host == UMAMI
        and path == "/script.js"
        and code == b"200"
        and mime == b"application/javascript"
        and hashlib.sha256(body).hexdigest() == UMAMI_SCRIPT
    ):
        return "matched"
    if host == HARBOR and code == b"200":
        if path == "/v2" and mime == b"text/html" and b"<title>Harbor</title>" in body:
            return "matched"
        if path == "/api/v2.0/ping" and mime == b"text/plain" and body == b"Pong":
            return "matched"
    if mime == b"application/json" and (
        host in DENIALS or host in (WIKI, ARGO, HARBOR, UMAMI, PR_AGENT, STATUS)
    ):
        try:
            data = json.loads(body, object_pairs_hook=unique_fields)
            if (
                host == STATUS
                and path == PATHS[STATUS]
                and code == b"200"
                and isinstance(data, dict)
                and set(data) == {"announcements", "authenticated", "oidc"}
                and isinstance(data["announcements"], list)
                and data["authenticated"] is True
                and data["oidc"] is False
            ):
                return "matched"
            if host == UMAMI and isinstance(data, dict):
                if (
                    path == "/api/heartbeat"
                    and code == b"200"
                    and set(data) == {"ok"}
                    and data["ok"] is True
                ):
                    return "matched"
                if (
                    path == "/api/websites"
                    and code == b"401"
                    and data
                    == {"error": {"message": "Unauthorized", "code": "unauthorized", "status": 401}}
                    and type(data["error"]["status"]) is int
                ):
                    return "matched"
            if host == PR_AGENT and (path, code, data) in (
                ("/", b"200", {"status": "ok"}),
                (PR_AGENT_ABSENT, b"404", {"detail": "Not Found"}),
            ):
                return "matched"
            if host == ARGO and isinstance(data, dict):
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
            if (
                registry
                and code == b"401"
                and isinstance(data, dict)
                and set(data) == {"errors"}
                and isinstance(data["errors"], list)
                and len(data["errors"]) == 1
                and isinstance(data["errors"][0], dict)
                and data["errors"][0].get("code") == "UNAUTHORIZED"
            ):
                return "matched"
            if (
                host == MONORI
                and path == MONORI_MODE
                and code == b"200"
                and isinstance(data, dict)
                and set(data) == {"enabled", "ssoOnly"}
                and all(v is True for v in data.values())
            ):
                return "matched"
            if (
                host in DENIALS
                and path == PATHS[host]
                and code == b"401"
                and data == {"detail": DENIALS[host]}
            ):
                return "matched"
            if (
                host == WIKI
                and code == b"200"
                and isinstance(data, dict)
                and all(
                    data.get(k, True) is v
                    for k, v in (("user", None), ("writable", False), ("bootstrap_required", False))
                )
            ):
                return "matched"
        except (ValueError, RecursionError):
            pass
    return "unexpected-application-response"


def verdict(before, after, routes):
    if before != after:
        return "dns-changed"
    if not isinstance(before, dict) or not before.get("A") or before.get("AAAA") != []:
        return "dns-incomplete-or-unsupported"
    if not all(address in routes for address in before["A"]):
        return "outside-reviewed-entrances"
    if any(routes[address] != "matched" for address in before["A"]):
        return "advertised-path-not-verified"
    return "advertised-paths-matched"


def main():
    catalog = yaml.safe_load(CATALOG.read_text())
    ips = {s: str(ipaddress.IPv4Address(d["publicIP"])) for s, d in catalog["replicas"].items()}
    if (
        set(ips) != {"home", "nl", "moscow"}
        or len(set(ips.values())) != 3
        or not set(PATHS) <= set(questions(catalog))
    ):
        msg = "unreviewed inventory"
        raise ValueError(msg)
    with ThreadPoolExecutor(3) as pool:

        def dns():
            return dict(pool.map(lambda s: observe(s, ips[s], list(PATHS)), ips))

        before = dns()
        routes = {
            h: dict(zip(ips.values(), pool.map(lambda ip: check(h, ip), ips.values()), strict=True))
            for h in PATHS
        }
        after = dns()
    cases = {
        s: {
            h + "/" + t: verdict(before[s][h + "/" + t], after[s][h + "/" + t], routes[h])
            for h in PATHS
            for t in ("udp", "tcp")
        }
        for s in ips
    }
    self_ip = {
        site: {
            key: before[site][key] == after[site][key] == {"A": [ip], "AAAA": []}
            for key in cases[site]
        }
        for site, ip in ips.items()
    }
    direct_pass = all(
        outcome == "matched" for answers in routes.values() for outcome in answers.values()
    )
    target_pass = direct_pass and all(all(rows.values()) for rows in self_ip.values())
    print(
        json.dumps(
            {
                "before": before,
                "https": routes,
                "after": after,
                "cases": cases,
                "selfIP": self_ip,
                "allDirectMatched": direct_pass,
                "sampledTargetMatched": target_pass,
            },
            sort_keys=True,
        )
    )
    return int(not target_pass)


if __name__ == "__main__":
    raise SystemExit(main())
