#!/usr/bin/env python3
"""Live MFA gateway acceptance, NOT a 3x-ui login or native SSO test.

Explicit temporary observer/admission writes; never reads/resets owner factors or
native panel passwords. No screenshots, traces, HTML, cookies or OTPs are saved.
Native policy/outpost caches may briefly retain the preceding denial, so
admission is retried a bounded number of times. The empty-login POST exercises
native CSRF + POST parsing without any real native username or password; the
missing-cookie step models the exact expired-session branch without forging a
JWT, and the real native login UI then handles the resulting 401 itself via
top-level navigation.
"""

import argparse

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--run", action="store_true")
parser.add_argument(
    "--wait-refresh",
    action="store_true",
    help="Also wait beyond actual five-minute provider token lifetime",
)
parser.add_argument(
    "--public-edge",
    choices=["109.120.141.60", "109.173.40.247"],
    default="109.120.141.60",
)
args = parser.parse_args()
if not args.run:
    parser.error("--run required for temporary live fixtures")
import base64
import hashlib
import hmac
import json
import secrets
import socket
import struct
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from typing import cast

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Request, Response, sync_playwright

BASE = "https://auth.socrat.alchemmist.xyz"
HTTP_OK = 200
HTTP_BAD_REQUEST = 400
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_UNAUTHORIZED_STATUS = 401
HTTP_REDIRECTED = 302
original = socket.getaddrinfo
socket.getaddrinfo = lambda h, *a, **kw: original(
    "109.173.40.247"
    if h == "auth.socrat.alchemmist.xyz"
    else args.public_edge
    if h == "vpn.alchemmist.xyz"
    else h,
    *a,
    **kw,
)
SSH = [
    "ssh",
    "-o",
    "Hostname=109.173.40.247",
    "-o",
    "HostKeyAlias=[socrat.alchemmist.xyz]:2222",
    "socrat-0",
]
credential = json.loads(
    subprocess.check_output([*SSH, "cat ~/.cache/homelab-authentik/credentials.json"])
)


def api(method: str, path: str, data: object | None = None) -> object:
    """Perform the HTTP request and return its response."""
    req = urllib.request.Request(
        BASE + "/api/v3/" + path,
        method=method,
        headers={
            "Authorization": "Bearer " + credential["AUTHENTIK_BOOTSTRAP_TOKEN"],
            "Content-Type": "application/json",
        },
        data=json.dumps(data).encode() if data is not None else None,
    )
    with urllib.request.urlopen(req, timeout=45) as r:
        body = r.read()
        return json.loads(body) if body else None


app = cast("dict[str, object]", api("GET", "core/applications/xui-panel/"))
owner = next(
    g
    for g in cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", api("GET", "core/groups/?name=homelab-owner"))["results"],
    )
    if g["name"] == "homelab-owner"
)
bindings = [
    b
    for b in cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", api("GET", "policies/bindings/?page_size=1000"))["results"],
    )
    if b["target"] == app["pk"]
]
if len(bindings) != 1:
    msg = "The gateway application must keep exactly one policy binding"
    raise RuntimeError(msg)
if bindings[0]["group"] != owner["pk"]:
    msg = "The policy binding must keep the homelab-owner group"
    raise RuntimeError(msg)
if bindings[0].get("user"):
    msg = "The policy binding must target only the group, never a single user"
    raise RuntimeError(msg)
launch = cast("str", app["meta_launch_url"])
if urllib.parse.urlparse(launch).hostname != "vpn.alchemmist.xyz":
    msg = "The application launch host must remain vpn.alchemmist.xyz"
    raise RuntimeError(msg)
username = "xui-gateway-smoke-" + uuid.uuid4().hex[:10]
password = secrets.token_urlsafe(32)
observer = next(
    g
    for g in cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", api("GET", "core/groups/?name=homelab-observer"))["results"],
    )
    if g["name"] == "homelab-observer"
)
user = cast(
    "dict[str, object]",
    api(
        "POST",
        "core/users/",
        {
            "username": username,
            "name": "Temporary VPN gateway acceptance",
            "email": username + "@example.invalid",
            "groups": [observer["pk"]],
            "is_active": True,
        },
    ),
)
binding: dict[str, object] | None = None
try:
    api(
        "POST",
        "core/users/" + str(user["pk"]) + "/set_password/",
        {"password": password},
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(
            args=[
                "--host-resolver-rules=MAP auth.socrat.alchemmist.xyz 109.173.40.247,"
                " MAP vpn.alchemmist.xyz " + args.public_edge
            ]
        )
        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        challenge: dict[str, str] = {}
        components: list[str] = []
        errors: list[bool] = []
        denials: list[bool] = []
        authorization_scopes: list[str] = []

        def observe(response: object) -> None:
            """Perform the observe operation."""
            r = cast("Response", response)
            parsed = urllib.parse.urlparse(r.url)
            if (
                parsed.hostname == "auth.socrat.alchemmist.xyz"
                and parsed.path == "/application/o/authorize/"
            ):
                authorization_scopes.extend(
                    urllib.parse.parse_qs(parsed.query).get("scope", [""])[0].split()
                )
            if r.status == HTTP_FORBIDDEN and parsed.hostname in [
                "auth.socrat.alchemmist.xyz",
                "vpn.alchemmist.xyz",
            ]:
                denials.append(True)
                print("Native policy HTTP denial:", r.status, flush=True)
            if "/api/v3/flows/executor/" not in r.url or r.status not in [
                HTTP_OK,
                HTTP_BAD_REQUEST,
            ]:
                return
            try:
                data = cast("dict[str, str]", r.json())
                component = data.get("component")
                if component:
                    components.append(component)
                    print("Native stage:", component, flush=True)
                if component == "ak-stage-authenticator-totp":
                    challenge.clear()
                    challenge.update(data)
            except (ValueError, TypeError, IndexError, KeyError, AttributeError):
                pass

        page.on("response", observe)
        page.on(
            "pageerror",
            lambda _e: (
                errors.append(True)
                if urllib.parse.urlparse(page.url).hostname == "auth.socrat.alchemmist.xyz"
                else None
            ),
        )
        page.goto(launch)
        page.locator("input[name=uidField]").wait_for(timeout=30000)
        page.locator("input[name=uidField]").fill(username)
        page.locator("input[type=password]").filter(visible=True).fill(password)
        page.locator("button[type=submit]").click()
        denied = False
        for _step in range(100):
            if page.locator("ak-stage-authenticator-totp").is_visible():
                source = (
                    challenge.get("secret")
                    or challenge.get("secret_key")
                    or urllib.parse.parse_qs(
                        urllib.parse.urlparse(challenge.get("config_url", "")).query
                    ).get("secret", [None])[0]
                )
                if not source:
                    msg = "Fixture-only TOTP setup challenge unavailable"
                    raise RuntimeError(msg)
                key = base64.b32decode(source.upper() + "=" * ((-len(source)) % 8))
                sig = hmac.new(
                    key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1
                ).digest()
                offset = sig[-1] & 15
                otp = str(
                    (struct.unpack(">I", sig[offset : offset + 4])[0] & 0x7FFFFFFF) % 1000000
                ).zfill(6)
                stage = page.locator("ak-stage-authenticator-totp")
                stage.locator("input[name=code]").fill(otp)
                stage.locator("button[type=submit]").click()
                stage.wait_for(state="hidden", timeout=30000)
            native_denied = (
                urllib.parse.urlparse(page.url).hostname == "auth.socrat.alchemmist.xyz"
                and "permission denied" in page.locator("body").inner_text().lower()
            )
            if "ak-stage-access-denied" in components or denials or native_denied:
                denied = True
                break
            if (
                urllib.parse.urlparse(page.url).hostname == "vpn.alchemmist.xyz"
                and page.locator("input[type=password]").count()
            ):
                msg = "Non-owner reached native panel login without admission"
                raise AssertionError(msg)
            page.wait_for_timeout(500)
        if not denied:
            text = page.locator("body").inner_text().lower()
            print(
                "Denied-state classification:",
                urllib.parse.urlparse(page.url).hostname,
                [
                    x
                    for x in [
                        "permission",
                        "denied",
                        "forbidden",
                        "unauthorized",
                        "error",
                        "redirect",
                        "bad request",
                        "invalid",
                        "access",
                    ]
                    if x in text
                ],
                "body characters:",
                len(text),
                flush=True,
            )
        if not denied or "ak-stage-authenticator-totp" not in components:
            msg = "Expected native MFA and non-owner policy denial"
            raise RuntimeError(msg)
        print(
            "PASS: real native MFA completed; "
            "ordinary observer denied by owner-only application policy",
            flush=True,
        )
        inspection = context.request.get(
            BASE + "/api/v3/flows/inspector/default-provider-authorization-implicit-consent/"
        )
        if inspection.status not in (HTTP_FORBIDDEN, HTTP_NOT_FOUND):
            msg = "Fixture inspector access denied"
            raise RuntimeError(msg)
        print("PASS: fixture inspector access denied", inspection.status)
        binding = cast(
            "dict[str, object]",
            api(
                "POST",
                "policies/bindings/",
                {
                    "target": app["pk"],
                    "user": user["pk"],
                    "order": 90000 + secrets.randbelow(10000),
                    "enabled": True,
                    "failure_result": False,
                },
            ),
        )
        for _attempt in range(8):
            page.goto(launch)
            page.wait_for_timeout(1800)
            if (
                urllib.parse.urlparse(page.url).hostname == "vpn.alchemmist.xyz"
                and page.locator("input[type=password]").count()
            ):
                break
            if page.locator("ak-stage-consent").is_visible():
                page.locator("ak-stage-consent button[name=continue]").click()
            page.wait_for_timeout(1000)
        else:
            msg = "Explicit fixture admission did not reach native login"
            raise AssertionError(msg)
        cookies = cast("list[dict[str, str]]", context.cookies("https://vpn.alchemmist.xyz"))
        proxy = [c for c in cookies if c["name"].startswith("authentik_proxy")]
        if not proxy or not all(c["secure"] and c["httpOnly"] for c in proxy):
            msg = "Proxy cookies must be Secure and HttpOnly"
            raise RuntimeError(msg)
        if not page.locator("input[type=password]").count():
            msg = "Test must remain at native login screen"
            raise RuntimeError(msg)
        print(
            "PASS: admitted fixture reached separate native 3x-ui password screen; "
            "proxy cookies Secure/HttpOnly",
            flush=True,
        )
        transport = page.evaluate(
            """async base=>{
   const c=await fetch(base+'csrf-token',{credentials:'same-origin'});
   const token=(await c.json()).obj;
   const form={'Content-Type':'application/x-www-form-urlencoded',
    'X-CSRF-Token':token,
    'X-Requested-With':'XMLHttpRequest'};
   const r=await fetch(base+'login',
    {method:'POST',credentials:'same-origin',headers:form,
     body:'username=&password='});
   return {csrf:c.status,status:r.status,redirected:r.redirected,
    json:(r.headers.get('content-type')||'').includes('json')};
  }""",
            launch,
        )
        if transport != {
            "csrf": HTTP_OK,
            "status": HTTP_OK,
            "redirected": False,
            "json": True,
        }:
            msg = "Native CSRF + safe empty-login POST must return native JSON without redirect"
            raise RuntimeError(msg)
        print(
            "PASS: native CSRF + safe empty-login POST returns native JSON, no redirect",
            flush=True,
        )
        context.clear_cookies(name=__import__("re").compile("^authentik_proxy"))
        missing = page.evaluate(
            """async base=>{
   const form={'X-Requested-With':'XMLHttpRequest',
    'Content-Type':'application/x-www-form-urlencoded'};
   const r=await fetch(base+'login',
    {method:'POST',credentials:'same-origin',headers:form,body:'username=&password='});
   return {status:r.status,redirected:r.redirected,origin:new URL(r.url).origin};
  }""",
            launch,
        )
        if missing != {
            "status": HTTP_UNAUTHORIZED_STATUS,
            "redirected": False,
            "origin": "https://vpn.alchemmist.xyz",
        }:
            msg = "Missing/expired gateway session must return a same-origin 401"
            raise RuntimeError(msg)
        print(
            "PASS: missing/expired gateway session returns same-origin 401, not Failed to fetch",
            flush=True,
        )
        page.locator("input[autocomplete=username]").fill("gateway-recovery-nonexistent-fixture")
        page.locator("input[type=password]").fill(secrets.token_urlsafe(24))
        if page.locator("input[autocomplete=one-time-code]").count():
            page.locator("input[autocomplete=one-time-code]").fill("000000")
        rejected: list[int] = []
        page.on(
            "response",
            lambda r: (
                rejected.append(cast("Response", r).status)
                if cast("Response", r).request.method == "POST"
                and urllib.parse.urlparse(cast("Response", r).url).path
                == urllib.parse.urlparse(launch).path + "login"
                else None
            ),
        )
        page.locator("button[type=submit]").click()
        for _attempt in range(100):
            page.wait_for_timeout(200)
            proxy = [
                c
                for c in cast("list[dict[str, str]]", context.cookies("https://vpn.alchemmist.xyz"))
                if c["name"].startswith("authentik_proxy")
            ]
            if (
                HTTP_UNAUTHORIZED_STATUS in rejected
                and proxy
                and page.url == launch
                and page.locator("input[type=password]").count()
            ):
                break
        else:
            msg = "Native UI did not recover missing gateway session"
            raise AssertionError(msg)
        if HTTP_OK in rejected:
            msg = "Synthetic native credentials must never reach the backend"
            raise RuntimeError(msg)
        print(
            "PASS: actual native login submit handles 401 and returns via top-level SSO; "
            "no native password attempted",
            flush=True,
        )

        response = context.request.get(
            launch + "panel/api/server/status",
            headers={"Authorization": "Bearer deliberately-invalid-probe"},
            max_redirects=0,
        )
        if response.status != HTTP_UNAUTHORIZED_STATUS:
            msg = "Invalid machine Bearer must return native 401 even with gateway browser cookies"
            raise RuntimeError(msg)
        print(
            "PASS: invalid machine Bearer returns native 401 "
            "even with authenticated gateway browser cookies"
        )
        if args.wait_refresh:
            if "offline_access" not in authorization_scopes:
                msg = "Live proxy authorization must request offline_access"
                raise RuntimeError(msg)
            navigations: list[bool] = []
            page.on(
                "request",
                lambda r: (
                    navigations.append(True)
                    if cast("Request", r).is_navigation_request()
                    and urllib.parse.urlparse(cast("Request", r).url).hostname
                    == "auth.socrat.alchemmist.xyz"
                    else None
                ),
            )
            page.goto("about:blank")
            print("Waiting past real five-minute proxy access-token lifetime", flush=True)
            page.wait_for_timeout(315000)
            page.goto(launch)
            page.locator("input[type=password]").wait_for(timeout=30000)
            print(
                "Native proxy browser IdP roundtrip after expiry:",
                bool(navigations),
                flush=True,
            )
            if not all(
                c["secure"] and c["httpOnly"]
                for c in cast("list[dict[str, str]]", context.cookies("https://vpn.alchemmist.xyz"))
                if c["name"].startswith("authentik_proxy")
            ):
                msg = "Proxy cookies must remain Secure and HttpOnly after expiry"
                raise RuntimeError(msg)
            print(
                "PASS: gateway authorization returns after real five-minute expiry; "
                "Secure preserved (not a silent-refresh claim)",
                flush=True,
            )
        anonymous = browser.new_context()
        r = anonymous.request.get(
            launch,
            headers={
                "X-authentik-username": "alchemmist",
                "X-authentik-groups": "homelab-owner",
            },
            max_redirects=0,
        )
        if r.status != HTTP_REDIRECTED:
            msg = "Forged identity headers must not bypass gateway authentication"
            raise RuntimeError(msg)
        print("PASS: forged identity headers do not bypass gateway authentication")
        if errors:
            msg = "Authentik JS error observed"
            raise RuntimeError(msg)
        browser.close()
except (
    AssertionError,
    AttributeError,
    ImportError,
    IndexError,
    KeyError,
    OSError,
    PlaywrightError,
    RuntimeError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
) as error:
    print("Acceptance failed (sanitized):", type(error).__name__, flush=True)
    raise SystemExit(1) from error
finally:
    try:
        if binding:
            api("DELETE", "policies/bindings/" + cast("str", binding["pk"]) + "/")
    finally:
        api("DELETE", "core/users/" + str(user["pk"]) + "/")
    print("Temporary observer identity and exact admission binding removed", flush=True)
