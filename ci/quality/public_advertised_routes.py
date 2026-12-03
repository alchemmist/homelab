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
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import cast

import yaml

from ci.quality import openhands_public_auth
from ci.quality.public_dns_snapshot import observe, questions
from ci.quality.public_web_catalog import CATALOG

# The verdict vocabulary this observer reports. Every branch of ``probe_path`` and
# ``verdict`` returns one of these strings; the caller only ever compares them.
Verdict = str
# Answers for one host: family to advertised addresses.
DnsAnswers = dict[str, list[str] | None]
DnsObservation = Mapping[str, DnsAnswers]
# Verdict of every reviewed entrance address, keyed by address.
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
# Only public reads and anonymous denials. No webhook, OAuth callback or model invocation.
JSON_FIELDS = {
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
    BLOG: "/",
    VENICE: "/v1/models",
    REMARK: "/api/v1/user",
    MONORI: "/api/auth/me",
    WIKI: "/api/auth/me",
    ARGO: "/api/v1/applications",
    HARBOR: "/v2/",
}
MONORI_MODE = "/api/auth/oidc/status"
ADDITIONAL = {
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
# curl exits 28 when ``--max-time`` elapses; the LMS login probe is expected to.
CURL_TIMEOUT_STATUS = 28
# The reviewed wishlist stylesheet size; drift needs a fresh baseline.
WISHLIST_CSS_LENGTH = 17556
# Every reviewed site is expected to advertise IPv4 only, with an empty AAAA set.
EXPECTED_FAMILIES = ("A", "AAAA")
# Every reviewed site is expected to differ per protocol, so each name is
# observed over both UDP and TCP.
DNS_PROTOCOLS = ("udp", "tcp")
# The reviewed inventory is exactly these three entrance replicas.
EXPECTED_SITES = {"home", "nl", "moscow"}
# One worker per replica: the observer never parallelises beyond the entrances.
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
    for path in (PATHS[host], *ADDITIONAL.get(host, ())):
        outcome = probe_path(host, ip, path)
        if outcome != "matched":
            return outcome
    return "matched"


def probe_path(host: str, ip: str, path: str) -> Verdict:
    """Read one HTTPS path through fixed entrance ``ip`` and classify the answer.

    Connects only to the reviewed address (``--resolve``, never DNS), follows no
    redirect, and never sends a cookie, credential, or request body. The verdict
    names the closest matching review so a reader can tell "not published here"
    from "answered something we did not review".
    """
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
        str(LIMIT),
        "--resolve",
        f"{host}:443:{ip}",
        "--header",
        "Accept-Encoding: identity",
        "--write-out",
        "\\n%{response_code} %{content_type}"
        + ("\\n%header{www-authenticate}" if registry else "")
        + ("\\n%header{location}" if status_policy or login else ""),
        url,
    ]
    try:
        r = subprocess.run(args, capture_output=True, timeout=9, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "client-failed"
    if r.returncode:
        return {
            7: "connect-failed",
            28: "timeout",
            35: "tls-handshake-failed",
            60: "tls-verification-failed",
            63: "oversize",
        }.get(r.returncode, "transfer-failed")
    output = r.stdout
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
    if host == IMG or (host == RANCHER and path == "/ping"):
        expected = (b"204", b"", b"") if host == IMG else (b"200", b"text/plain", b"pong")
        return "matched" if (code, mime, body) == expected else "unexpected-application-response"
    if (host, path) in JSON_FIELDS:
        expected_code, fields = JSON_FIELDS[host, path]
        if code == expected_code and mime == b"application/json":
            try:
                data = json.loads(body, object_pairs_hook=unique_fields)
                if isinstance(data, dict) and all(
                    type(data.get(key)) is type(value) and data[key] == value
                    for key, value in cast("Mapping[str, object]", fields).items()
                ):
                    return "matched"
            except (ValueError, RecursionError):
                pass
        return "unexpected-application-response"
    if login:
        return "matched" if code == b"303" else "unexpected-login-status"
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
        host == BLOG
        and code == b"200"
        and mime == b"text/html"
        and b"<title>Personal blog of Anton Grishin</title>" in body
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


def verdict(before: object, after: object, routes: RouteVerdicts) -> Verdict:
    """Compare two DNS reads of one name and grade the HTTPS verdicts they imply.

    A name is only "advertised-paths-matched" when both reads agree, advertise
    IPv4 with no IPv6, and every advertised address was verified.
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

    Exits non-zero unless every reviewed path matched through every entrance and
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
        or not set(PATHS) <= set(questions(catalog))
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
