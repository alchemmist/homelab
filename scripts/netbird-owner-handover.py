#!/usr/bin/env python3
"""Exact-subject native handover, ONLY after the owner personally completes OIDC.

Run on socrat-0; reads the existing private one-day PAT. Default is read-only.
No password, MFA, email lookup/merge, user creation, DB writes or watcher. PUT
once only: upstream atomically demotes the previous owner to admin. No retries.
"""

import argparse
import base64
import datetime
import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import IO, cast, override

UUID = "9e33877a-3eaa-4541-98eb-8cdc10088ef6"
OWNER_LOGIN_MAX_SECONDS = 86400
CONNECTOR = "authentik-dbkcr0p119kc73917k1g"
EMAIL = "anton.ingrish@gmail.com"
TECHNICAL = "CiQ5MzkxYWJkMy02ZDdhLTRiZDQtOGU2NS1jOWI5MDdkNTJjMDISBWxvY2Fs"
ROOT = Path.home() / ".local/state/netbird-internal-stage/journal"
BASE = "https://netbird.socrat.alchemmist.xyz/api/"


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def subject(uuid: str = UUID, connector: str = CONNECTOR) -> str:
    """Encode the raw owner UUID and connector into the protobuf subject string."""
    a, b = uuid.encode(), connector.encode()
    return (
        base64.b64encode(b"\x0a" + bytes([len(a)]) + a + b"\x12" + bytes([len(b)]) + b)
        .decode()
        .rstrip("=")
    )


def target_user(users: "list[dict[str, object]]", expected: str) -> "dict[str, object]":
    """Resolve the exact owner user from the subject encoding, refusing look-alikes."""
    if expected != subject():
        msg = "refusing subject: requires encoded raw owner UUID plus exact connector, never email"
        raise ValueError(msg)
    matches = [u for u in users if u["id"] == expected]
    if len(matches) != 1:
        msg = "exact owner identity absent/ambiguous: personally log in first; no email fallback"
        raise ValueError(msg)
    u = matches[0]
    if (
        u["email"] != EMAIL
        or u.get("idp_id") != CONNECTOR
        or u.get("is_service_user") is not False
        or u.get("is_blocked") is not False
        or u.get("pending_approval")
        or u.get("status") != "active"
    ):
        msg = "owner identity fields mismatch; refusing UUID/email substitution"
        raise ValueError(msg)
    stamp = datetime.datetime.fromisoformat(cast("str", u["last_login"]))
    age = datetime.datetime.now(datetime.UTC) - stamp
    if not 0 <= age.total_seconds() < OWNER_LOGIN_MAX_SECONDS:
        msg = "no recent genuine owner OIDC login evidence"
        raise ValueError(msg)
    owner: dict[str, object] = u
    return owner


def network_snapshot(
    api: Callable[[str], "list[dict[str, object]]"], *, allow_owner_device: bool = False
) -> "list[dict[str, object]]":
    """Verify that no network grants remain and collect the sole allowed owner device."""
    for name in ["setup-keys", "policies", "networks"]:
        if api(name) != []:
            msg = "unexpected network grants; stop"
            raise ValueError(msg)
    peers = api("peers")
    if not peers:
        return []
    if (
        not allow_owner_device
        or len(peers) != 1
        or peers[0].get("user_id") != subject()
        or peers[0].get("approval_required") is not False
        or peers[0].get("login_expired") is not False
    ):
        msg = "only one exact-owner approved personal device may preexist"
        raise ValueError(msg)
    return [
        {
            "id": peers[0]["id"],
            "user_id": peers[0]["user_id"],
            "approval_required": False,
            "login_expired": False,
        }
    ]


def main() -> None:
    """Hand over NetBird ownership to the exact reviewed subject user.

    A private PAT is never forwarded to a redirect
    destination; standard trusted TLS only, with no
    certificate bypass, redirect or mutation retries.
    """
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--subject", required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm-personal-login-and-native-transfer", action="store_true")
    p.add_argument("--allow-existing-owner-device", action="store_true")
    a = p.parse_args()
    require(a.subject == subject(), "wrong encoded raw UUID/connector")
    token = json.loads((ROOT / "bootstrap.json").read_text())["personal_access_token"]

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        @override
        def redirect_request(
            self,
            _req: urllib.request.Request,
            _fp: IO[bytes],
            _code: int,
            _msg: str,
            _headers: Message,
            _newurl: str,
        ) -> "urllib.request.Request | None":
            return None

    opener = urllib.request.build_opener(NoRedirect)

    def api(path: str, body: object = None) -> "list[dict[str, object]]":
        request = urllib.request.Request(
            BASE + path,
            headers={
                "Authorization": "Token " + token,
                "Content-Type": "application/json",
            },
            data=None if body is None else json.dumps(body).encode(),
            method="GET" if body is None else "PUT",
        )
        with opener.open(request, timeout=20) as r:
            payload: list[dict[str, object]] = json.load(r)
            return payload

    accounts = api("accounts")
    require(len(accounts) == 1, "account/local-auth guard failed")
    account = accounts[0]
    settings = cast("dict[str, object]", account["settings"])
    require(settings["local_auth_disabled"], "account/local-auth guard failed")
    require(
        accounts[0]["id"]
        == json.loads((ROOT / "bootstrap-complete.json").read_text())["account_id"],
        "wrong account",
    )
    network_before = network_snapshot(api, allow_owner_device=a.allow_existing_owner_device)
    users = api("users")
    target = target_user(users, a.subject)
    owners = [u for u in users if u["role"] == "owner"]
    require(
        len(owners) == 1
        and owners[0]["id"] == TECHNICAL
        and owners[0]["email"] == "netbird-bootstrap@internal.invalid",
        "expected technical owner only; no replay",
    )
    require(target["role"] == "user", "unexpected target role")
    if not a.apply:
        print(
            "Exact UUID+connector+email and recent login verified; read-only plan: "
            "native user -> owner, technical owner -> admin"
        )
        return
    require(
        a.confirm_personal_login_and_native_transfer,
        "personal owner login attestation required",
    )
    journal = ROOT / "stage4-owner-handover-before.json"
    fd = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"users": users, "account_id": accounts[0]["id"]}, f)
    api(
        "users/" + urllib.parse.quote(cast("str", target["id"]), safe=""),
        {"role": "owner", "auto_groups": target["auto_groups"], "is_blocked": False},
    )
    after = api("users")
    if [u["id"] for u in after if u["role"] == "owner"] != [target["id"]]:
        msg = "post-transfer owner mismatch; stop"
        raise ValueError(msg)
    if next(u for u in after if u["id"] == TECHNICAL)["role"] != "admin":
        msg = "technical owner was not demoted"
        raise ValueError(msg)
    expected_roles = {u["id"]: u["role"] for u in users}
    expected_roles.update({target["id"]: "owner", TECHNICAL: "admin"})
    if {u["id"]: u["role"] for u in after} != expected_roles:
        msg = "unexpected other user/role change"
        raise ValueError(msg)
    if network_snapshot(api, allow_owner_device=a.allow_existing_owner_device) != network_before:
        msg = "unexpected post-transfer network grants/device identity change"
        raise ValueError(msg)
    print(
        "Native owner transfer verified. Technical PAT remains private; "
        "existing owner device preserved; no network or other human role granted."
    )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
        print(
            "BLOCKED: "
            + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
            + ". Inspect private journal; never blindly retry."
        )
        raise SystemExit(2) from exc
