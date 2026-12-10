#!/usr/bin/env python3
"""Explicit live branding acceptance: temporary observer, real MFA/OIDC, cleanup.

No real owner password/MFA is read or reset. No QR/secret/session traces are saved.
Name resolution is process-local public-edge resolution: verified TLS/SNI is kept and
no system DNS changes are made.
Requires Playwright + Chromium. Run from the owner Mac with --run.
"""

import argparse

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--run",
    action="store_true",
    help="Explicitly authorize temporary acceptance fixtures",
)
parser.add_argument(
    "--public-edge",
    choices=["109.173.40.247", "109.120.141.60"],
    default="109.173.40.247",
)
parser.add_argument(
    "--mobile-webkit",
    action="store_true",
    help="Exercise the mobile layout and a rejected enrollment code before retrying",
)
args = parser.parse_args()
if not args.run:
    parser.error("--run is required for a live fixture test")
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

BASE = "https://auth.socrat.alchemmist.xyz"
import socket

_original_getaddrinfo = socket.getaddrinfo
GRAFANA_OK = 200
EXECUTOR_STATUSES = (200, 400)


GaiResult = list[
    tuple[Literal[socket.AddressFamily.AF_INET], socket.SocketKind, int, str, tuple[str, int]]
    | tuple[
        Literal[socket.AddressFamily.AF_INET6],
        socket.SocketKind,
        int,
        str,
        tuple[str, int, int, int] | tuple[int, bytes],
    ]
]


def public_auth(
    host: str | bytes | None,
    port: bytes | str | int | None = None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> GaiResult:
    """Resolve the reviewed public-edge hostname to the pinned edge address."""
    target = args.public_edge if host == "auth.socrat.alchemmist.xyz" else host
    return _original_getaddrinfo(target, port, family, type, proto, flags)


socket.getaddrinfo = public_auth
SSH = [
    "ssh",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "Hostname=109.173.40.247",
    "-o",
    "HostKeyAlias=[socrat.alchemmist.xyz]:2222",
    "socrat-0",
]
credential: dict[str, object] = json.loads(
    subprocess.check_output([*SSH, "cat ~/.cache/homelab-authentik/credentials.json"])
)


def api(method: str, path: str, data: dict[str, object] | None = None) -> dict[str, object]:
    """Perform the reviewed Authentik API request and return its decoded body."""
    req = urllib.request.Request(
        BASE + "/api/v3/" + path,
        method=method,
        headers={
            "Authorization": "Bearer " + str(credential["AUTHENTIK_BOOTSTRAP_TOKEN"]),
            "Content-Type": "application/json",
        },
        data=json.dumps(data).encode() if data is not None else None,
    )
    with urllib.request.urlopen(req, timeout=45) as r:
        b = r.read()
        return json.loads(b) if b else {}


import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse
import uuid

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Response, sync_playwright

username = "theme-smoke-" + uuid.uuid4().hex[:10]
password = secrets.token_urlsafe(32)
from typing import cast

results = cast(
    "list[dict[str, object]]",
    api("GET", "core/groups/?name=homelab-observer")["results"],
)
group = next(x for x in results if x["name"] == "homelab-observer")
user = api(
    "POST",
    "core/users/",
    {
        "username": username,
        "name": "Temporary theme acceptance probe",
        "email": username + "@example.invalid",
        "groups": [group["pk"]],
        "is_active": True,
    },
)
try:
    api(
        "POST",
        "core/users/" + str(user["pk"]) + "/set_password/",
        {"password": password},
    )
    with sync_playwright() as p:
        browser = (
            p.webkit.launch()
            if args.mobile_webkit
            else p.chromium.launch(
                args=["--host-resolver-rules=MAP auth.socrat.alchemmist.xyz " + args.public_edge]
            )
        )
        page = (
            browser.new_page(viewport={"width": 390, "height": 650}, is_mobile=True, has_touch=True)
            if args.mobile_webkit
            else browser.new_page(viewport={"width": 1440, "height": 960})
        )
        rejected_code = False
        last: dict[str, object] = {}
        totp_challenge: dict[str, object] = {}
        components: list[object] = []
        errors: list[str] = []

        def observe(response: object) -> None:
            """Log the flow executor responses and captured stage components."""
            r = cast("Response", response)
            if "/api/v3/flows/executor/" in r.url and r.status in (EXECUTOR_STATUSES):
                try:
                    data = cast("dict[str, object]", r.json())
                    last.clear()
                    last.update(data)
                    print(
                        "Executor result:",
                        r.status,
                        data.get("type"),
                        data.get("component"),
                        "errors:",
                        bool(data.get("response_errors")),
                    )
                    if data.get("component"):
                        components.append(data["component"])
                    if data.get("component") == "ak-stage-authenticator-totp":
                        totp_challenge.clear()
                        totp_challenge.update(data)
                except (
                    ValueError,
                    TypeError,
                    IndexError,
                    KeyError,
                    AttributeError,
                    PlaywrightError,
                ):
                    pass

        page.on("response", observe)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("https://grafana.socrat.alchemmist.xyz/login/generic_oauth")
        page.locator('input[name="uidField"]').wait_for()
        page.locator('input[name="uidField"]').fill(username)
        page.locator("input[type=password]").filter(visible=True).fill(password)
        page.locator("button[type=submit]").click()
        page.wait_for_timeout(2000)
        for _step in range(60):
            if page.locator("ak-stage-authenticator-totp").is_visible():
                print("Native TOTP enrollment presented")
                source = (
                    totp_challenge.get("secret")
                    or totp_challenge.get("secret_key")
                    or urllib.parse.parse_qs(
                        urllib.parse.urlparse(str(totp_challenge.get("config_url", ""))).query
                    ).get("secret", [None])[0]
                )
                if not source:
                    msg = "TOTP setup data unavailable"
                    raise RuntimeError(msg)
                key = base64.b32decode(str(source).upper() + "=" * ((-len(str(source))) % 8))
                sig = hmac.new(
                    key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1
                ).digest()
                offset = sig[-1] & 15
                code = str(
                    (struct.unpack(">I", sig[offset : offset + 4])[0] & 0x7FFFFFFF) % 1000000
                ).zfill(6)
                stage = page.locator("ak-stage-authenticator-totp")
                if args.mobile_webkit and not rejected_code:
                    wrong = str((int(code) + 1) % 1000000).zfill(6)
                    stage.locator("input[name=code]").fill(wrong)
                    with page.expect_response(
                        lambda r: (
                            "/api/v3/flows/executor/" in cast("Response", r).url
                            and cast("Response", r).request.method == "POST"
                        )
                    ) as rejection:
                        stage.locator("button[type=submit]").click()
                    if not cast("dict[str, object]", rejection.value.json()).get("response_errors"):
                        msg = "Expected native enrollment error"
                        raise RuntimeError(msg)
                    rejected_code = True
                    print("Rejected TOTP enrollment code; retrying in the same form")
                    continue
                stage.locator("input[name=code]").fill(code)
                stage.locator("button[type=submit]").click()
                stage.wait_for(state="hidden", timeout=30000)
            elif page.locator("ak-stage-consent").is_visible():
                print("Native consent presented")
                slug = urllib.parse.urlparse(page.url).path.strip("/").split("/")[-1]
                inspection = page.request.get(BASE + "/api/v3/flows/inspector/" + slug + "/")
                if inspection.status not in (403, 404):
                    msg = "Observer must not inspect flows"
                    raise RuntimeError(msg)
                if page.get_by_role("button", name="Open flow inspector").is_visible():
                    msg = "Observer must not see the flow inspector control"
                    raise RuntimeError(msg)
                print("Observer native inspector access denied:", inspection.status)
                stage = page.locator("ak-stage-consent")
                stage.locator("button[name=continue]").click()
                stage.wait_for(state="hidden", timeout=30000)
            elif urllib.parse.urlparse(page.url).hostname == "grafana.socrat.alchemmist.xyz":
                resp = page.request.get("https://grafana.socrat.alchemmist.xyz/api/user")
                if resp.status != GRAFANA_OK:
                    page.wait_for_timeout(500)
                    continue
                profile = cast("dict[str, object]", resp.json())
                if profile["login"] != username:
                    msg = "Grafana session carries a different identity than the fixture"
                    raise RuntimeError(msg)
                if profile.get("isGrafanaAdmin"):
                    msg = "Observer must not be a Grafana server admin"
                    raise RuntimeError(msg)
                if "ak-stage-authenticator-totp" not in components:
                    msg = "TOTP stage missing from the observed flow"
                    raise RuntimeError(msg)
                if "ak-stage-consent" not in components:
                    msg = "Consent stage missing from the observed flow"
                    raise RuntimeError(msg)
                print(
                    "PASS: native browser password + TOTP + consent + Grafana OIDC; "
                    "observer is not server admin"
                )
                break
            page.wait_for_timeout(500)
        else:
            msg = "Browser roundtrip did not complete"
            raise RuntimeError(msg)
        print("Browser JS errors:", len(errors))
        if errors:
            msg = "Browser JS errors must stay empty"
            raise RuntimeError(msg)
        browser.close()
finally:
    try:
        api("DELETE", "core/users/" + str(user["pk"]) + "/")
        print("Temporary Authentik theme identity removed")
    finally:
        source = Path(__file__).with_name("identity-grafana-smoke.py").read_text()
        cleanup = source.split('cleanup = """', 1)[1].split('"""', 1)[0]
        cleanup = cleanup.replace(
            "user.get('name')=='Temporary SSO acceptance probe'",
            "user.get('name') in ['Temporary theme acceptance probe',"
            "'Temporary SSO acceptance probe']",
        )
        subprocess.run(
            [*SSH, "python3", "-"],
            input=("target=" + repr(username) + "\n" + cleanup).encode(),
            check=True,
            timeout=60,
        )
