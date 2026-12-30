"""One-time baseline for the dedicated Dev database, never an upgrade or reset."""

import os
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict


def bootstrap() -> None:
    """Allow an empty schema or a previous committed Dev initialization only."""
    url = os.environ["MIGRATION_URL"]
    info = conninfo_to_dict(url)
    if (
        info.get("host") != "ledger-dev-rw.monori-dev-db.svc.cluster.local"
        or info.get("dbname") != "monori_dev"
        or info.get("sslmode") != "verify-full"
        or "hostaddr" in info
    ):
        msg = "Wrong Dev bootstrap target"
        raise RuntimeError(msg)
    with psycopg.connect(url, connect_timeout=6) as db:
        db.execute("SET LOCAL lock_timeout = '8s'")
        db.execute("SELECT pg_advisory_xact_lock(824)")
        if db.execute("SELECT current_database(), current_user").fetchone() != (
            "monori_dev",
            "monori_owner",
        ):
            msg = "Wrong Dev database or migration owner"
            raise RuntimeError(msg)
        if db.execute("SELECT to_regclass('public.dev_initialized')").fetchone() != (None,):
            return
        if db.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone() != (
            0,
        ):
            msg = "Refusing to seed a nonempty Dev schema"
            raise RuntimeError(msg)
        db.execute(Path("/app/server/postgres/0021_oidc_identities.sql").read_text())
        db.execute("INSERT INTO alembic_version VALUES ('0021')")
        db.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO monori_app"
        )
        db.execute("REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM monori_app")
        db.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO monori_app")
        db.execute("GRANT SELECT ON accounts, transactions, budgets, categories TO monori_console")
        db.execute(
            "INSERT INTO category_group_types (type, transaction_sign, is_goal) VALUES "
            "('income', 1, 0), ('expense', -1, 0), ('goal', -1, 1)"
        )
        db.execute(
            "WITH seed AS (INSERT INTO users (email, email_canonical, password_hash, created_at) "
            "VALUES ('dev@example.invalid','dev@example.invalid','disabled',"
            "CURRENT_TIMESTAMP::text) "
            "RETURNING id) INSERT INTO accounts (user_id,name,type) "
            "SELECT id,'Synthetic cash','cash' FROM seed"
        )
        db.execute("CREATE TABLE dev_initialized (initialized_at timestamptz NOT NULL)")
        db.execute("INSERT INTO dev_initialized VALUES (CURRENT_TIMESTAMP)")


bootstrap()
