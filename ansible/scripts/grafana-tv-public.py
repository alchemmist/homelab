#!/usr/bin/env python3
"""Audit/create native public sharing for ONE living-room dashboard, no anonymous org."""

import argparse
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import cast, override

SERVICE = "kube-prometheus-stack-grafana"
HOST = SERVICE + ".cattle-monitoring-system.svc.cluster.local"
KUBECTL = ["kubectl", "-n", "cattle-monitoring-system"]
HTTP_PORT = 80
UID = "socrat-traffic-light"
STATE = Path("/var/lib/homelab-grafana-tv-public")
HTTP_OK = 200
HTTP_CREATED = 201
HTTP_NOT_FOUND = 404
PUBLIC_TOKEN_HEX_LENGTH = 32


def need(*, ok: bool, msg: str) -> None:
    """Raise an error when a required condition is not met."""
    if not ok:
        raise RuntimeError(msg)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never transfer the administrative request to a second destination."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Refuse redirects for both reads and publication."""


def transport() -> tuple[str, urllib.request.OpenerDirector]:
    """Check the fixed internal Service identity once per locked audit or apply."""
    spec = json.loads(
        subprocess.check_output(
            [*KUBECTL, "get", "svc", SERVICE, "-o", "json"], timeout=12, stderr=subprocess.DEVNULL
        )
    )["spec"]
    need(
        ok=spec.get("type") == "ClusterIP"
        and any(
            port["name"] == "http-web" and port["port"] == HTTP_PORT and port["protocol"] == "TCP"
            for port in spec["ports"]
        ),
        msg="Unexpected Grafana Service",
    )
    answers = subprocess.check_output(
        ["dig", "+short", "+nosearch", "+time=2", "+tries=1", "@10.43.0.10", HOST + ".", "A"],
        env={"HOME": "/dev/null", "PATH": os.environ.get("PATH", os.defpath)},
        text=True,
        timeout=5,
    ).split()
    need(
        ok=len(answers) == 1
        and answers[0] == spec["clusterIP"]
        and ipaddress.IPv4Address(answers[0]) in ipaddress.IPv4Network("10.43.0.0/16"),
        msg="Unverified Grafana DNS answer",
    )
    return "http://" + answers[0], urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({})
    )


def main() -> None:
    """Run the command-line entry point."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    p.add_argument(
        "--health-only",
        action="store_true",
        help="Check the internal route without admin credentials or publication state",
    )
    a = p.parse_args()
    if a.health_only:
        if a.apply or a.approve_plan_hash is not None:
            p.error("Health check cannot be combined with publication options")
        origin, opener = transport()
        req = urllib.request.Request(origin + "/api/health", headers={"Host": HOST})
        with opener.open(req, timeout=8) as response:
            need(
                ok=response.status == HTTP_OK
                and json.loads(response.read(8192)).get("database") == "ok",
                msg="Grafana health not confirmed",
            )
        print(json.dumps({"healthy": True, "applied": False}))
        return
    os.umask(0o077)
    need(ok=not STATE.is_symlink(), msg="Unsafe state")
    STATE.mkdir(mode=0o700, exist_ok=True)
    need(
        ok=STATE.stat().st_uid == 0 and not STATE.stat().st_mode & 0o077,
        msg="Unsafe state ownership",
    )
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        need(
            ok=not (STATE / "uncertain.json").exists(),
            msg="Uncertain previous publication; inspect privately",
        )
        origin, opener = transport()
        secret = json.loads(
            subprocess.check_output(
                [*KUBECTL, "get", "secret", "socrat-grafana-admin", "-o", "json"],
                stderr=subprocess.DEVNULL,
            )
        )["data"]
        auth = base64.b64encode(
            base64.b64decode(secret["admin-user"])
            + b":"
            + base64.b64decode(secret["admin-password"])
        ).decode()

        def api(
            method: str, path: str, data: dict[str, object] | None = None
        ) -> tuple[int, dict[str, object]]:
            req = urllib.request.Request(
                origin + path,
                method=method,
                headers={
                    "Host": HOST,
                    "Authorization": "Basic " + auth,
                    "Content-Type": "application/json",
                },
                data=None if data is None else json.dumps(data).encode(),
            )
            try:
                with opener.open(req, timeout=20) as r:
                    return r.status, cast("dict[str, object]", json.load(r))
            except urllib.error.HTTPError as e:
                return e.code, cast("dict[str, object]", json.load(e))

        code, settings = api("GET", "/api/admin/settings")
        anonymous = cast("dict[str, object]", settings.get("auth.anonymous", {}))
        need(
            ok=code == HTTP_OK and anonymous.get("enabled") in [False, "false"],
            msg="Organization anonymous access drift; refuse publication",
        )
        code, dashboard = api("GET", "/api/dashboards/uid/" + UID)
        dash = cast("dict[str, object]", dashboard["dashboard"])
        need(ok=code == HTTP_OK and dash["uid"] == UID, msg="Unexpected dashboard")
        endpoint = "/api/dashboards/uid/" + UID + "/public-dashboards"
        code, before = api("GET", endpoint)
        desired = {
            "isEnabled": True,
            "annotationsEnabled": False,
            "timeSelectionEnabled": False,
            "share": "public",
        }
        if code == HTTP_OK:
            need(
                ok=(STATE / "after.json").exists(),
                msg="Existing unowned public share; do not adopt",
            )
            owned = json.loads((STATE / "after.json").read_text())
            need(
                ok=before["uid"] == owned["uid"]
                and before["accessToken"] == owned["accessToken"]
                and all(before.get(k) == v for k, v in desired.items()),
                msg="Public share drift",
            )
            print(json.dumps({"operations": 0, "applied": False, "dashboard": UID}))
            return
        need(ok=code == HTTP_NOT_FOUND, msg="Unexpected sharing API response")
        context = {
            "dashboard": dashboard,
            "share_before": before,
            "desired": desired,
            "tool": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        }
        digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
        if a.apply:
            need(ok=a.approve_plan_hash == digest, msg="Fresh exact plan approval required")
            (STATE / "before.json").write_text(json.dumps(context))
            (STATE / "uncertain.json").write_text(json.dumps({"plan_hash": digest}))
            code, _after = api("POST", endpoint, desired)
            need(
                ok=code in [HTTP_OK, HTTP_CREATED],
                msg="Public share create failed; no fallback to anonymous Viewer",
            )
            code, verify = api("GET", endpoint)
            need(
                ok=code == HTTP_OK and all(verify.get(k) == v for k, v in desired.items()),
                msg="Public sharing readback failed",
            )
            code, unchanged = api("GET", "/api/dashboards/uid/" + UID)
            need(
                ok=code == HTTP_OK and unchanged["dashboard"] == dashboard["dashboard"],
                msg="Dashboard content changed during publication",
            )
            (STATE / "after.json").write_text(json.dumps(verify))
            token = cast("str", verify["accessToken"])
            need(
                ok=len(token) == PUBLIC_TOKEN_HEX_LENGTH
                and all(c in "0123456789abcdef" for c in token),
                msg="Unexpected public URL identifier",
            )
            url = (
                "https://grafana.socrat.alchemmist.xyz/public-dashboards/"
                + token
                + "?kiosk=1&hideLogo=1&autofitpanels=true&socratTv=1"
            )
            (STATE / "fully-url.json").write_text(json.dumps({"startURL": url}))
            (STATE / "uncertain.json").unlink()
        print(
            json.dumps(
                {
                    "operations": 1,
                    "plan_hash": digest,
                    "applied": a.apply,
                    "dashboard": UID,
                    "anonymous_org_access": False,
                }
            )
        )


if __name__ == "__main__":
    main()
