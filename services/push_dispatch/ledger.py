"""Private stage receipts; the public broker ticket never carries a GitHub payload."""

from __future__ import annotations

import json
import re
import uuid
from typing import TYPE_CHECKING

import psycopg

if TYPE_CHECKING:
    from collections.abc import Mapping

BLOG = "blog-updates-worker"
WIKI = "wiki-openapi-worker"
STAGES = {
    BLOG: ("validate", "generate", "create-pr"),
    WIKI: ("check", "render", "create-pr", "close-older"),
}
LIMIT = 2_000_000


class ConflictError(Exception):
    """The same semantic stage already has a different immutable input."""


def _sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{40}", value):
        raise ValueError
    return value


def _event(tenant: str, event: Mapping[str, object], after: str) -> dict[str, object]:
    repo = event.get("repository")
    expected = "alchemmist/blog" if tenant == BLOG else "alchemmist/socrat-bot"
    if not isinstance(repo, dict) or repo.get("full_name") != expected:
        raise ValueError
    return {
        "after": after,
        "before": _sha(event.get("before")),
        "ref": "refs/heads/main",
        "repository": {"full_name": expected},
    }


def project(tenant: str, stage: str, payload: Mapping[str, object]) -> tuple[str, str] | None:
    """Retain only stage inputs; bypass non-main pushes without enqueuing them."""
    if stage not in STAGES[tenant]:
        raise ValueError
    data: dict[str, object]
    if tenant == BLOG or stage == "check":
        event = (
            payload
            if stage == "validate"
            else payload.get("body", payload)
            if stage == "check"
            else payload.get("event")
        )
        if not isinstance(event, dict):
            raise ValueError
        if event.get("ref") != "refs/heads/main" or event.get("deleted"):
            if stage not in ("check", "validate"):
                raise ValueError
            return None
        after = _sha(event.get("after"))
        data = _event(tenant, event, after)
        if stage not in ("validate", "check"):
            field = "selection" if stage == "generate" else "decision"
            data = {"event": data, field: payload[field]}
    else:
        after = _sha(payload.get("after"))
        data = {"after": after}
        if stage == "create-pr":
            data["markdown"] = payload["markdown"]
        elif stage == "close-older":
            data.update({k: payload[k] for k in ("number", "status", "url") if k in payload})
    body = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(body) > LIMIT:
        raise ValueError
    return after, body


class Ledger:
    """Use a separate database role and database for each worker."""

    def __init__(self, dsn: str, tenant: str) -> None:
        """Bind the immutable application identity outside all request data."""
        if tenant not in STAGES:
            raise ValueError
        self.tenant = tenant
        self.dsn = dsn

    def connect(self) -> psycopg.Connection[tuple[object, ...]]:
        """Keep transactions local to one state transition."""
        return psycopg.connect(
            self.dsn,
            sslmode="verify-full",
            sslrootcert="/pg/ca.crt",
            connect_timeout=4,
            options="-c statement_timeout=5000",
        )

    def submit(self, stage: str, payload: Mapping[str, object]) -> str | None:
        """Never reset the processing fence or extend expiry on duplicate delivery."""
        projection = project(self.tenant, stage, payload)
        if projection is None:
            return None
        revision, body = projection
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO push_stage(id,tenant,stage,revision,body,expires_at) VALUES "
                "(%s,%s,%s,%s,%s,clock_timestamp()+interval '20 seconds') ON "
                "CONFLICT(tenant,stage,revision) DO NOTHING",
                (uuid.uuid4(), self.tenant, stage, revision, body),
            )
            row = conn.execute(
                "SELECT id,body FROM push_stage WHERE tenant=%s AND stage=%s AND revision=%s",
                (self.tenant, stage, revision),
            ).fetchone()
            if not row or row[1] != body:
                raise ConflictError
            return str(row[0])

    def pending(self) -> str | None:
        """Select the oldest live request without starting abandoned writes later."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE push_stage SET state='hold' WHERE tenant=%s AND state='queued' "
                "AND expires_at<=clock_timestamp()",
                (self.tenant,),
            )
            row = conn.execute(
                "SELECT id FROM push_stage WHERE tenant=%s AND state='queued' ORDER BY "
                "created_at,id LIMIT 1",
                (self.tenant,),
            ).fetchone()
            return str(row[0]) if row else None

    def claim(self, ticket: str) -> tuple[str, str] | None:
        """Only a committed transition may issue a request to the local worker."""
        with self.connect() as conn:
            row = conn.execute(
                "UPDATE push_stage SET state='claimed',claimed_at=clock_timestamp() WHERE "
                "tenant=%s AND id=%s AND state='queued' AND expires_at>clock_timestamp() "
                "RETURNING stage,body",
                (self.tenant, ticket),
            ).fetchone()
            return (str(row[0]), str(row[1])) if row else None

    def finish(self, ticket: str, result: str | None) -> None:
        """Quarantine any uncertain effect, including an invalid worker response."""
        with self.connect() as conn:
            changed = conn.execute(
                "UPDATE push_stage SET state=%s,result=%s,finished_at=clock_timestamp() "
                "WHERE tenant=%s AND id=%s AND state='claimed'",
                ("done" if result is not None else "hold", result, self.tenant, ticket),
            )
            if changed.rowcount != 1:
                raise ConflictError

    def receipt(self, ticket: str) -> str | None:
        """Return the original result, never a successful placeholder."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state,result FROM push_stage WHERE tenant=%s AND id=%s",
                (self.tenant, ticket),
            ).fetchone()
        if not row or row[0] == "hold":
            raise ConflictError
        return str(row[1]) if row[0] == "done" else None
