#!/usr/bin/env python3
"""Explicit acceptance test: temporary observer, real MFA/OIDC, then fixture cleanup.

Run from the owner Mac with private DNS/WireGuard. Never tests as the real owner.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.cookiejar
import json
import secrets
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

root = Path.home() / ".cache/homelab-authentik"
base = "https://auth.socrat.alchemmist.xyz"
runtime = json.loads(
    __import__("subprocess").check_output(
        [
            "ssh",
            "-o",
            "Hostname=109.173.40.247",
            "-o",
            "HostKeyAlias=[socrat.alchemmist.xyz]:2222",
            "socrat-0",
            "cat ~/.cache/homelab-authentik/credentials.json",
        ]
    )
)


if TYPE_CHECKING:
    from email.message import Message
    from typing import IO
    from urllib.request import Request


def _field(mapping: dict[str, object], key: str, default: str = "") -> str:
    """Read a JSON mapping field as a plain string for strict URL handling."""
    value = mapping.get(key, default)
    return value if isinstance(value, str) else default


def _json_object(value: object) -> dict[str, object]:
    """Return parsed JSON as a string-keyed mapping for strict field access."""
    if not isinstance(value, dict):
        msg = "Expected a JSON object from Authentik"
        raise TypeError(msg)
    return {str(key): item for key, item in value.items()}


def admin(method: str, path: str, data: object = None) -> dict[str, object] | None:
    """Perform the admin operation."""
    req = urllib.request.Request(
        base + "/api/v3/" + path,
        method=method,
        headers={
            "Authorization": "Bearer " + runtime["AUTHENTIK_BOOTSTRAP_TOKEN"],
            "Content-Type": "application/json",
        },
        data=json.dumps(data).encode() if data is not None else None,
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        payload: bytes = r.read()
        result = json.loads(payload) if payload else None
    return cast("dict[str, object] | None", result)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> Request | None:
        """Refuse redirects so credentials are never forwarded."""
        return None


jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)


def browser(url: str, data: object = None) -> tuple[int, Message, bytes]:
    """Perform the HTTP request and return its response."""
    headers = {"Content-Type": "application/json", "Referer": base + "/"}
    for c in jar:
        if (
            "csrf" in c.name
            and c.value
            and c.domain in ["auth.socrat.alchemmist.xyz", ".socrat.alchemmist.xyz"]
        ):
            headers["X-authentik-CSRF"] = c.value
    req = urllib.request.Request(
        url,
        headers=headers,
        data=json.dumps(data).encode() if data is not None else None,
    )
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        if e.code in [301, 302, 303, 307]:
            e.headers.replace_header("Location", urllib.parse.urljoin(url, e.headers["Location"]))
            return e.code, e.headers, b""
        raise RuntimeError("Browser request failed with HTTP " + str(e.code)) from e


username = "identity-smoke-" + uuid.uuid4().hex[:10]
password = secrets.token_urlsafe(32)
group_response = admin("GET", "core/groups/?name=homelab-observer")
if group_response is None:
    msg = "Authentik returned no group listing"
    raise RuntimeError(msg)
rows = group_response.get("results")
group = (
    next(
        (row for row in rows if isinstance(row, dict) and row.get("name") == "homelab-observer"),
        None,
    )
    if isinstance(rows, list)
    else None
)
if group is None:
    msg = "homelab-observer group not found"
    raise RuntimeError(msg)
user = admin(
    "POST",
    "core/users/",
    {
        "username": username,
        "name": "Temporary SSO acceptance probe",
        "email": username + "@example.invalid",
        "groups": [group["pk"]],
        "is_active": True,
    },
)
if user is None or user.get("pk") is None:
    msg = "Authentik did not return a probe identity ID"
    raise RuntimeError(msg)
user_pk = user["pk"]
try:
    admin(
        "POST",
        "core/users/" + str(user_pk) + "/set_password/",
        {"password": password},
    )
    status, headers, body = browser("https://grafana.socrat.alchemmist.xyz/login/generic_oauth")
    target = headers["Location"]
    for _step in range(30):
        if "/if/flow/" in target or "/api/v3/flows/executor/" in target:
            if "/if/flow/" in target:
                browser(urllib.parse.urljoin(base, target))
            p = urllib.parse.urlparse(target)
            slug = p.path.strip("/").split("/")[-1]
            executor = (
                urllib.parse.urljoin(base, target)
                if "/api/v3/flows/executor/" in target
                else base
                + "/api/v3/flows/executor/"
                + slug
                + "/?"
                + urllib.parse.urlencode({"query": p.query})
            )
            status, headers, body = browser(executor)
            if status in [301, 302, 303, 307]:
                target = headers["Location"]
                continue
            challenge = cast("dict[str, object]", json.loads(body))
            for _inner in range(12):
                component = challenge.get("component")
                kind = challenge.get("type")
                # Challenge data, TOTP secrets and OAuth parameters stay in memory.
                if kind == "redirect" or component == "xak-flow-redirect":
                    target = urllib.parse.urljoin(base, _field(challenge, "to"))
                    break
                data: object
                if component == "ak-stage-identification":
                    data = {"uid_field": username}
                elif component == "ak-stage-password":
                    data = {"password": password}
                elif component == "ak-stage-authenticator-totp":
                    seed = str(
                        challenge.get("secret")
                        or challenge.get("secret_key")
                        or urllib.parse.parse_qs(
                            urllib.parse.urlparse(str(challenge.get("config_url", ""))).query
                        ).get("secret", [""])[0]
                    )
                    if not seed:
                        print("TOTP challenge fields:", sorted(challenge.keys()))
                        msg = "TOTP setup format needs driver update"
                        raise RuntimeError(msg)
                    secret: bytes = base64.b32decode(seed.upper() + "=" * ((-len(seed)) % 8))
                    h = hmac.new(
                        secret, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1
                    ).digest()
                    o = h[-1] & 15
                    data = {
                        "code": str(
                            (struct.unpack(">I", h[o : o + 4])[0] & 0x7FFFFFFF) % 1000000
                        ).zfill(6)
                    }
                elif component == "ak-stage-consent":
                    data = {"consent": True, "token": challenge.get("token")}
                else:
                    raise RuntimeError("Unhandled browser challenge: " + str(component))
                status, inner_headers, body = browser(executor, data)
                challenge = cast(
                    "dict[str, object]",
                    {"type": "redirect", "to": inner_headers["Location"]}
                    if status in [301, 302, 303, 307]
                    else json.loads(body),
                )
            else:
                msg = "Too many flow challenges"
                raise RuntimeError(msg)
        else:
            status, else_headers, body = browser(urllib.parse.urljoin(base, target))
            if status in [301, 302, 303, 307]:
                target = else_headers["Location"]
            elif "grafana.socrat.alchemmist.xyz" in urllib.parse.urljoin(base, target):
                _ignored_user, _ignored_msg, body = browser(
                    "https://grafana.socrat.alchemmist.xyz/api/user"
                )
                profile = _json_object(json.loads(body))
                if profile.get("login") != username:
                    msg = "Unexpected Grafana identity"
                    raise RuntimeError(msg)
                if profile.get("isGrafanaAdmin"):
                    msg = "Observer unexpectedly received server-admin"
                    raise RuntimeError(msg)
                _ignored_orgs_status, _ignored_orgs_msg, body = browser(
                    "https://grafana.socrat.alchemmist.xyz/api/user/orgs"
                )
                if any(org.get("role") != "Viewer" for org in json.loads(body)):
                    msg = "Observer received unexpected organization rights"
                    raise RuntimeError(msg)
                print(
                    "Grafana password + TOTP + consent + OIDC roundtrip passed; "
                    "observer is Viewer, not admin"
                )
                break
            else:
                msg = "Unexpected final non-Grafana page"
                raise RuntimeError(msg)
    else:
        msg = "Too many redirects"
        raise RuntimeError(msg)
finally:
    admin("DELETE", "core/users/" + str(user_pk) + "/")
    print("Temporary Authentik acceptance identity removed")
    # The private gateway intentionally strips Basic Authorization. Cleanup uses
    # the internal service from the owner node, not a change to gateway policy.
    import subprocess

    cleanup = """import base64,json,os,subprocess,urllib.request
os.environ['K3S_CONFIG_FILE']='/dev/null'
k=['kubectl','--kubeconfig','/etc/rancher/k3s/k3s.yaml','-n','cattle-monitoring-system']
x=json.loads(subprocess.check_output(k+['get','secret','socrat-grafana-admin','-o','json']))['data']
ip=subprocess.check_output(k+['get','service','kube-prometheus-stack-grafana','-o','jsonpath={.spec.clusterIP}'],text=True)
auth='Basic '+base64.b64encode(base64.b64decode(x['admin-user'])+b':'+base64.b64decode(x['admin-password'])).decode()
def api(method,path):
 req=urllib.request.Request('http://'+ip+path,method=method,headers={'Authorization':auth})
 with urllib.request.urlopen(req,timeout=30) as r:return json.load(r)
for user in api('GET','/api/users/search?query='+target)['users']:
 if user['login']==target and user.get('name')=='Temporary SSO acceptance probe':api('DELETE','/api/admin/users/'+str(user['id']))
print('Temporary Grafana acceptance profile removed')
"""
    subprocess.run(
        [
            "ssh",
            "-o",
            "Hostname=109.173.40.247",
            "-o",
            "HostKeyAlias=[socrat.alchemmist.xyz]:2222",
            "socrat-0",
            "python3",
            "-",
        ],
        input=("target=" + repr(username) + "\n" + cleanup).encode(),
        check=True,
        timeout=60,
    )
