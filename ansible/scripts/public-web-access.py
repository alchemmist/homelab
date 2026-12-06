#!/usr/bin/env python3
"""Read-only compatibility audit: external Authentik proxy creation is retired."""

import argparse
import fcntl
import hashlib
import json
import os
import urllib.request
from pathlib import Path
from typing import cast, override

OWNER = "homelab-public-web-v1"
API_TIMEOUT_SECONDS = 30
MAX_PAGES = 1000
PAGE_SIZE = 100
RECONCILING_STATES = ["applying", "uncertain-stop"]
STATE_MODE_MASK = 0o077
STATE_DIR_MODE = 0o700
UMASK = 0o077
Builder = dict[str, list["dict[str, object]"]]


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded JSON value to its mapping."""
    return cast("dict[str, object]", value)


def require(ok: object, message: str) -> None:
    """Execute require."""
    if not ok:
        raise ValueError(message)


def unique(rows: "list[dict[str, object]]", key: str, value: object) -> "dict[str, object]":
    """Execute unique."""
    matches = [r for r in rows if r.get(key) == value]
    require(len(matches) == 1, "Missing/ambiguous reviewed " + key)
    return matches[0]


class API:
    """Public web access policy API client."""

    def __init__(self, path: str) -> None:
        """Initialize the public API client."""
        credentials = _g(json.loads(Path(path).read_text()))
        self.token = cast("str", credentials["AUTHENTIK_BOOTSTRAP_TOKEN"])

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            @override
            def redirect_request(self, *_args: object, **_kwargs: object) -> None:
                return None

        self.http = urllib.request.build_opener(NoRedirect)

    def call(
        self, method: str, path: str, body: "dict[str, object] | None" = None
    ) -> "dict[str, object] | None":
        """Call a pinned public web API endpoint after path validation."""
        require(not path.startswith("/") and "://" not in path, "Invalid API path")
        req = urllib.request.Request(
            "https://auth.socrat.alchemmist.xyz/api/v3/" + path,
            method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
            data=None if body is None else json.dumps(body).encode(),
        )
        with self.http.open(req, timeout=API_TIMEOUT_SECONDS) as r:
            b = r.read()
            return _g(json.loads(b)) if b else None

    def rows(self, path: str) -> "list[dict[str, object]]":
        """Collect all pages of rows for an API path."""
        rows: list[dict[str, object]] = []
        for page in range(1, MAX_PAGES):
            d = self.call(
                "GET",
                path + ("&" if "?" in path else "?") + f"page_size={PAGE_SIZE}&page={page}",
            )
            if d is None:
                empty = "Empty page response"
                raise ValueError(empty)
            rows.extend(cast("list[dict[str, object]]", d["results"]))
            pagination = _g(d.get("pagination", {}))
            if not pagination.get("next"):
                return rows
        msg = "Pagination exceeded"
        raise ValueError(msg)


def snapshot(api: API) -> Builder:
    """Execute snapshot."""
    return {
        k: api.rows(p)
        for k, p in {
            "apps": "core/applications/?superuser_full_list=true",
            "providers": "providers/proxy/",
            "groups": "core/groups/",
            "flows": "flows/instances/",
            "bindings": "policies/bindings/",
            "outposts": "outposts/instances/",
            "mfa": "stages/authenticator/validate/",
            "flowBindings": "flows/bindings/",
        }.items()
    }


def plan(
    s: Builder, services: "dict[str, dict[str, object]]"
) -> "tuple[list[object], dict[str, object]]":
    """Execute plan."""
    require(
        not services,
        "External Authentik proxy gates are retired; use native service authentication",
    )
    return [], unique(s["outposts"], "managed", "goauthentik.io/outposts/embedded")


def main() -> None:
    """Execute main."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--catalog", required=True)
    p.add_argument(
        "--credentials",
        default="/home/alchemmist/.cache/homelab-authentik/credentials.json",
    )
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    p.add_argument("--state", default="/var/lib/homelab-public-web-access")
    a = p.parse_args()
    os.umask(UMASK)
    root = Path(str(a.state))
    require(
        root.is_absolute() and not root.is_symlink(),
        "Private absolute state directory required",
    )
    if root.exists():
        require(
            root.stat().st_uid == os.geteuid() and not root.stat().st_mode & STATE_MODE_MASK,
            "Unsafe state directory",
        )
    root.mkdir(mode=STATE_DIR_MODE, parents=True, exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for r in root.glob("*/receipt.json"):
            receipt = _g(json.loads(r.read_text()))
            require(receipt["state"] not in RECONCILING_STATES, "Unreconciled partial run: stop")
        api = API(str(a.credentials))
        services = cast(
            "dict[str, dict[str, object]]", json.loads(Path(str(a.catalog)).read_text())
        )
        s = snapshot(api)
        ops, _outpost = plan(s, services)
        digest = hashlib.sha256(
            json.dumps(ops, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        print(
            json.dumps(
                {
                    "operations": len(ops),
                    "plan_hash": digest,
                    "applied": bool(a.apply and ops),
                    "hosts": [v["host"] for v in services.values()],
                }
            )
        )


if __name__ == "__main__":
    main()
