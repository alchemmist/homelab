"""Run inside the exact Canvas image, with no worker started and source mounted read-only."""

import asyncio
import json
import os
import re
import sqlite3
import ssl
import sys
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import asyncpg
from alembic import command
from alembic.config import Config
from openhands.automation import migrations
from sqlalchemy import event
from sqlalchemy.engine import Engine, make_url


def ident(name: str) -> str:
    """Quote a reviewed identifier, rejecting anything outside the safe charset."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        msg = "Unexpected identifier"
        raise ValueError(msg)
    return '"' + name + '"'


def schema(url: str) -> None:
    """Run the native Alembic migrations with a validating SSL context installed.

    The native Alembic environment uses pg8000; a validating
    SSLContext is installed instead of its limited string-mode
    adapter. No service or scheduler is run.
    """
    parsed = make_url(url)
    if parsed.query.get("ssl") != "verify-full":
        msg = "Connection URL must require TLS verification"
        raise ValueError(msg)
    os.environ["AUTOMATION_DB_URL"] = parsed.difference_update_query(["ssl"]).render_as_string(
        hide_password=False
    )
    os.environ["AUTOMATION_CREATE_DATABASE_IF_MISSING"] = "false"
    ctx = ssl.create_default_context(cafile=os.environ["PGSSLROOTCERT"])

    def tls(dialect: object, _rec: object, _args: object, kwargs: dict[str, object]) -> None:
        if getattr(dialect, "driver", None) != "pg8000":
            msg = "Unexpected Alembic driver reached the migration connection"
            raise ValueError(msg)
        if kwargs["host"] != parsed.host:
            msg = "Migration connection host drifted from the reviewed URL"
            raise ValueError(msg)
        kwargs["ssl_context"] = ctx

    event.listen(Engine, "do_connect", tls)
    try:
        cfg = Config()
        cfg.set_main_option("script_location", str(next(iter(migrations.__path__))))
        command.upgrade(cfg, "head")
    finally:
        event.remove(Engine, "do_connect", tls)
        os.environ["AUTOMATION_DB_URL"] = url


def _cv_timestamp(v: object, typ: str) -> datetime:
    """Normalize a reviewed timestamp variant to a datetime value."""
    d = datetime.fromisoformat(v) if isinstance(v, str) else cast("datetime", v)
    if typ == "timestamptz":
        return (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(UTC)
    return d


def cv(v: object, typ: str) -> object:
    """Convert one source cell to its reviewed PostgreSQL representation."""
    if v is None:
        return None
    if typ == "uuid":
        return uuid.UUID(str(v))
    if typ in ("json", "jsonb"):
        return json.dumps(
            json.loads(cast("str", v)),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    if typ in ("timestamp", "timestamptz"):
        return _cv_timestamp(v, typ)
    if typ == "bool":
        if v not in (0, 1):
            msg = "Unexpected boolean"
            raise ValueError(msg)
        return bool(v)
    return v


def _require_source_integrity(src: sqlite3.Connection) -> None:
    """Verify the mounted read-only source database passes the integrity gates."""
    if (
        src.execute("pragma integrity_check").fetchall() != [("ok",)]
        or src.execute("pragma foreign_key_check").fetchone()
    ):
        msg = "Source integrity check failed"
        raise ValueError(msg)


async def _require_same_revision(src: sqlite3.Connection, dst: asyncpg.Connection[object]) -> None:
    """Verify both sides sit at the reviewed Alembic revision before any copy."""
    if (
        src.execute("select version_num from alembic_version").fetchall() != [("037",)]
        or await dst.fetchval("select version_num from alembic_version") != "037"
    ):
        msg = "Revision mismatch"
        raise ValueError(msg)


async def _copy_tables(
    src: sqlite3.Connection,
    dst: asyncpg.Connection[object],
    tables: set[str],
    fk: list[tuple[str, str]],
) -> None:
    """Copy every table in reviewed dependency order, verifying each round-trip."""
    done = {"alembic_version"}
    while tables - done:
        batch = [
            t
            for t in sorted(tables - done)
            if all(r[1] in done or r[1] == t for r in fk if r[0] == t)
        ]
        if not batch:
            msg = "Dependency cycle"
            raise ValueError(msg)
        for t in batch:
            q = ident(t)
            meta = await dst.fetch(
                "select column_name,udt_name from information_schema.columns "
                "where table_schema='public' and table_name=$1 order by ordinal_position",
                t,
            )
            names = [cast("str", r[0]) for r in meta]
            types = [cast("str", r[1]) for r in meta]
            sn = {r[1] for r in src.execute("pragma table_info(" + q + ")")}
            if set(names) != sn:
                raise ValueError(("Column mismatch", t, sn ^ set(names)))
            cols = ",".join(map(ident, names))
            sel = "SELECT " + cols + " FROM " + q
            expected = [_normalize(r, types) for r in src.execute(sel)]
            before = await dst.fetch(sel)
            if before:
                raise ValueError(("Nonempty target", t, len(before)))
            if expected:
                await dst.executemany(
                    "INSERT INTO "
                    + q
                    + " ("
                    + cols
                    + ") VALUES ("
                    + ",".join("$" + str(i + 1) for i in range(len(names)))
                    + ")",
                    expected,
                )
            if Counter(expected) != Counter(_normalize(r, types) for r in await dst.fetch(sel)):
                raise ValueError(("Row mismatch", t))
            print(t, len(expected))
            done.add(t)


def _normalize(row: tuple[object, ...], types: list[str]) -> tuple[object, ...]:
    """Convert one source row with its reviewed column types."""
    return tuple(cv(v, k) for v, k in zip(row, types, strict=True))


async def transfer(url: str, source_path: Path) -> None:
    """Copy the verified source database into the target schema transactionally.

    In the non-trial mode the writer must already be stopped, and
    because a read-only WAL volume may not permit SQLite to create
    its shared memory file, recovery happens privately.
    """
    conn = await asyncpg.connect(
        make_url(url)
        .difference_update_query(["ssl"])
        .set(drivername="postgresql")
        .render_as_string(hide_password=False),
        ssl="verify-full",
        timeout=8,
    )
    dst = conn
    src = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
    src.execute("BEGIN")
    try:
        _require_source_integrity(src)
        tables = {
            n
            for (n,) in src.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
            )
        }
        async with dst.transaction():
            await dst.execute("SET LOCAL TIME ZONE 'UTC'")
            target = {
                r[0]
                for r in await dst.fetch(
                    "select tablename from pg_tables where schemaname='public'"
                )
            }
            if tables != target:
                raise ValueError(("Table mismatch", tables ^ target))
            await _require_same_revision(src, dst)
            fk = await dst.fetch(
                "select t.relname,p.relname from pg_constraint c "
                "join pg_class t on t.oid=c.conrelid join pg_class p on p.oid=c.confrelid "
                "where c.contype='f' and t.relnamespace='public'::regnamespace"
            )
            await _copy_tables(src, dst, tables, cast("list[tuple[str, str]]", fk))
            seq = await dst.fetch("select sequencename from pg_sequences where schemaname='public'")
            if seq:
                msg = "Reseed identities before cutover"
                raise ValueError(msg)
    finally:
        src.close()
        await dst.close()


if __name__ == "__main__":
    url = os.environ["AUTOMATION_DB_URL"]
    trial = sys.argv[1] == "trial"
    if sys.argv[1] not in ("trial", "final"):
        msg = "Choose exactly one of trial or final"
        raise ValueError(msg)
    url = url.replace("/openhands_automations?", "/oh_automation_trial?") if trial else url
    if make_url(url).database != ("oh_automation_trial" if trial else "openhands_automations"):
        msg = "Unexpected target database for the requested mode"
        raise ValueError(msg)
    schema(url)
    source = Path("/src/automations.db")
    if trial:
        asyncio.run(transfer(url, source))
    else:
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as work:
            cold = Path(work) / source.name
            for suffix in ("", "-wal", "-journal"):
                f = Path(str(source) + suffix)
                if f.exists():
                    shutil.copyfile(f, str(cold) + suffix)
            asyncio.run(transfer(url, cold))
