#!/usr/bin/env python3
"""Scoped native-API hosts.address migration. Default preview; no production SQL writes.

3x-ui v3.11.0 HostService.UpdateHostGroup reuses row IDs for same-inbound edits.
Hosts writes require admin scope (node-sync/node-admin only allow hosts/list).
Temporary admin worker expires after 20 minutes and is revoked on exit.
Never emits groups, credentials, subscription URLs, client identities or raw errors.
"""

import argparse
import copy
import importlib.util
import json
import re
import sqlite3
import time
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Protocol, cast

_spec = importlib.util.spec_from_file_location(
    "panel_native", Path(__file__).resolve().parents[1] / "ci/vpn/vpn-panel-session.py"
)
_LOAD_FAILURE = "panel native session helper is not loadable"
if _spec is None or _spec.loader is None:
    raise SystemExit(_LOAD_FAILURE)
native = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(native)
h = native.h
HOST_PORTS_MAX = 65536
MILLIS_THRESHOLD = 100000000000
MILLIS_DIVISOR = 1000
VERIFY_DRIFT_MAX_SECONDS = 600
VERIFY_AHEAD_SECONDS = 10
ARRAY_FIELDS = {
    "tags",
    "snis",
    "alpn",
    "pinned_peer_cert_sha256",
    "exclude_from_sub_types",
    "node_guids",
}


class PanelSession(Protocol):
    """Runtime surface of the panel-native admin session used below."""

    database: str
    state: Path

    def preview(self) -> object:
        """Return the preview payload for the session."""

    def open(self, digest: object) -> object:
        """Open the session with an approved digest."""

    def call(self, method: str, path: str, body: object = None) -> object:
        """Call one native API method."""

    def cleanup(self) -> object:
        """Revoke the temporary worker session."""


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded native mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one decoded native list."""
    return cast("list[object]", value)


def configuration(database: str | Path) -> "dict[str, object]":
    """Read one read-only canonical projection of the panel database."""
    with (
        closing(sqlite3.connect(h.check_path(database).as_uri() + "?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(":memory:")) as snapshot,
    ):
        source.backup(snapshot)
        return cast("dict[str, object]", h.projection(snapshot))


def expected_configuration(
    before: Mapping[str, object],
    old: str,
    new: str,
    group_id: object = None,
) -> "dict[str, object]":
    """Compute the configuration that a correct migration must produce."""
    expected: dict[str, object] = copy.deepcopy(dict(before))
    for row in cast("list[dict[str, object]]", expected["hosts"]):
        if row["address"] == old and (group_id is None or row["group_id"] == group_id):
            row["address"] = new
    return expected


def canonical_projection(config: Mapping[str, object]) -> "dict[str, object]":
    """Normalize array fields and sort every collection for stable comparison."""
    copied: dict[str, object] = copy.deepcopy(dict(config))
    for row in cast("list[dict[str, object]]", copied["hosts"]):
        if "sni_shared_random" in row:
            row["sni_shared_random"] = bool(row["sni_shared_random"])
        for key in ARRAY_FIELDS & row.keys():
            value: object = row[key]
            if isinstance(value, str):
                value = json.loads(value) if value else []
            row[key] = [] if value is None else value
        if not row.get("snis") and row.get("sni"):
            row["snis"] = [row["sni"]]
    sorted_rows = {
        key: sorted(cast("list[object]", rows), key=h.canonical) for key, rows in copied.items()
    }
    return cast("dict[str, object]", sorted_rows)


def verify_transition(
    before: Mapping[str, object],
    after: Mapping[str, object],
    old: str,
    new: str,
    group_id: object = None,
) -> bool:
    """Verify that the observed transition matches only the approved change."""
    expected = expected_configuration(before, old, new, group_id)
    after_hosts = cast("list[dict[str, object]]", after["hosts"])
    before_hosts = cast("list[dict[str, object]]", before["hosts"])
    actual = {cast("int | str", row["id"]): row for row in after_hosts}
    for row in cast("list[dict[str, object]]", expected["hosts"]):
        original = next(r for r in before_hosts if r["id"] == row["id"])
        changed = original["address"] == old and row["address"] == new
        observed = actual.get(cast("int | str", row["id"]), {})
        if changed and "updated_at" in row and observed.get("updated_at") != row["updated_at"]:
            stamp = observed.get("updated_at")
            if not isinstance(stamp, (int, float)):
                return False
            divisor = MILLIS_DIVISOR if stamp > MILLIS_THRESHOLD else 1
            seconds = stamp / divisor
            if not (
                time.time() - VERIFY_DRIFT_MAX_SECONDS
                <= seconds
                <= time.time() + VERIFY_AHEAD_SECONDS
            ):
                return False
            row["updated_at"] = stamp
    return canonical_projection(after) == canonical_projection(expected)


def payload(group: Mapping[str, object], old: str, new: str) -> "dict[str, object]":
    """Build the approved hosts update DTO for one group."""
    result: dict[str, object] = copy.deepcopy(dict(group))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cast("str", result.get("groupId", ""))):
        msg = "Invalid host group identity"
        raise ValueError(msg)
    hosts = result.get("hosts")
    if not isinstance(hosts, list) or not result.get("inboundIds"):
        msg = "Unexpected native host DTO"
        raise ValueError(msg)
    for index, value in enumerate(hosts):
        if value == old:
            hosts[index] = new
        elif cast("str", value).startswith(old + ":"):
            port = cast("str", value)[len(old) + 1 :]
            if not port.isdigit() or not 0 < int(port) < HOST_PORTS_MAX:
                msg = "Unexpected host port"
                raise ValueError(msg)
            hosts[index] = new + ":" + port
    if hosts == group["hosts"]:
        msg = "Native group does not contain the approved old address"
        raise ValueError(msg)
    return result


def preview(
    state: str | Path, old: str, new: str
) -> "tuple[PanelSession, dict[str, object], dict[str, object]]":
    """Preview the migration plan without any write."""
    import ipaddress

    if old == new or not all(ipaddress.ip_address(v).is_global for v in (old, new)):
        msg = "Require distinct public literal addresses"
        raise ValueError(msg)
    session = cast("PanelSession", native.NativeSession(state, worker_scope="admin"))
    before = configuration(session.database)
    rows = [r for r in cast("list[object]", before["hosts"]) if _g(r)["address"] == old]
    if not rows:
        msg = "No old-address rows; read acceptance instead of replaying"
        raise ValueError(msg)
    plan: dict[str, object] = {
        "session": session.preview(),
        "old": old,
        "new": new,
        "configuration_sha256": h.digest(before),
        "rows": len(rows),
        "groups": len({_g(r)["group_id"] for r in rows}),
    }
    return session, before, plan


def apply(state: str | Path, old: str, new: str, approval: str | None) -> "dict[str, object]":
    """Apply the approved migration and return the acceptance proof."""
    session, before, plan = preview(state, old, new)
    if approval != h.digest(plan):
        msg = "Fresh approved migration hash required"
        raise ValueError(msg)
    session.open(h.digest(plan["session"]))
    try:
        if configuration(session.database) != before:
            msg = "Configuration drift after credential creation"
            raise ValueError(msg)
        groups = _l(session.call("GET", "/hosts/list"))
        targets = {
            _g(r)["group_id"]
            for r in cast("list[object]", before["hosts"])
            if _g(r)["address"] == old
        }
        chosen = [g for g in groups if _g(g)["groupId"] in targets]
        if len(chosen) != len(targets) or {_g(g)["groupId"] for g in chosen} != targets:
            msg = "Native group ownership mismatch"
            raise ValueError(msg)
        candidates = [(_g(g), payload(_g(g), old, new)) for g in chosen]
        h.save(
            session.state / "host-migration-plan-private.json",
            {"plan": plan, "groups": chosen},
        )
        current = before
        for index, (group, candidate) in enumerate(candidates):
            if canonical_projection(configuration(session.database)) != canonical_projection(
                current
            ):
                msg = "Configuration drift before native host update"
                raise ValueError(msg)
            fresh = session.call("GET", "/hosts/get/" + cast("str", group["groupId"]))
            if fresh != group:
                msg = "Native host DTO drift before update"
                raise ValueError(msg)
            marker = session.state / ("host-uncertain-" + str(index) + ".json")
            h.save(
                marker,
                {
                    "group": group["groupId"],
                    "before_sha256": h.digest(current),
                    "state": "attempting",
                },
            )
            session.call("POST", "/hosts/update/" + cast("str", group["groupId"]), candidate)
            after = configuration(session.database)
            h.save(session.state / ("host-after-private-" + str(index) + ".json"), after)
            if not verify_transition(current, after, old, new, group["groupId"]):
                msg = "Native host invariant mismatch; stop, do not replay"
                raise RuntimeError(msg)
            h.save(
                session.state / ("host-verified-" + str(index) + ".json"),
                {"group": group["groupId"], "invariants": True},
            )
            marker.unlink()
            current = after
        if not verify_transition(before, current, old, new):
            msg = "Final host invariants failed"
            raise RuntimeError(msg)
        proof = {
            "host_rows_updated": plan["rows"],
            "groups_updated": plan["groups"],
            "identities_preserved": len(_l(current["clients"])),
            "bindings_preserved": len(_l(current["client_inbounds"])),
            "only_address_changed_semantically": True,
            "native_updated_at_and_null_false_normalization": True,
            "reload_performed": False,
            "subscription_delivery_unproven": True,
        }
        h.save(session.state / "host-migration-acceptance.json", proof)
    finally:
        session.cleanup()
    return dict(proof, temporary_tokens_removed=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--old-ip", required=True)
    p.add_argument("--new-ip", required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-sha256")
    a = p.parse_args()
    try:
        if a.apply:
            print(h.canonical(apply(a.state, a.old_ip, a.new_ip, a.approve_sha256)))
        else:
            preview_session, preview_before, plan = preview(a.state, a.old_ip, a.new_ip)
            del preview_session, preview_before
            print(
                h.canonical(
                    {
                        "approval_sha256": h.digest(plan),
                        "rows": plan["rows"],
                        "groups": plan["groups"],
                        "writes": 0,
                    }
                )
            )
    except (OSError, ValueError, RuntimeError, ImportError, sqlite3.Error):
        msg = (
            "Host migration stopped; inspect private receipts and readback, "
            "never replay writes blindly."
        )
        raise SystemExit(msg) from None
