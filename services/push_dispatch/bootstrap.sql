\set ON_ERROR_STOP on
SET lock_timeout = '3s';
SET statement_timeout = '30s';
SELECT db AS ledger_db, db || '_owner' AS ledger_owner, db || '_app' AS ledger_app,
       tenant AS ledger_tenant
FROM (VALUES ('blog-updates-worker', 'blog_updates_ledger'),
             ('wiki-openapi-worker', 'wiki_openapi_ledger')) AS targets(tenant, db)
WHERE tenant = :'tenant' AND current_database() = 'postgres'
  AND NOT pg_is_in_recovery()
  AND NOT EXISTS (SELECT FROM pg_database WHERE datname = db)
  AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname IN (db || '_owner', db || '_app'))
\gset
BEGIN;
CREATE ROLE :"ledger_owner" NOLOGIN;
CREATE ROLE :"ledger_app" NOLOGIN NOINHERIT CONNECTION LIMIT 6;
COMMIT;
CREATE DATABASE :"ledger_db" OWNER :"ledger_owner" TEMPLATE template0 ALLOW_CONNECTIONS false;
REVOKE ALL ON DATABASE :"ledger_db" FROM PUBLIC;
ALTER DATABASE :"ledger_db" ALLOW_CONNECTIONS true;
\connect :ledger_db
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '10s';
SET LOCAL ROLE :"ledger_owner";
SET LOCAL search_path = public;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
\ir schema.sql
ALTER TABLE push_stage ADD CONSTRAINT ledger_tenant CHECK (tenant = :'ledger_tenant');
GRANT CONNECT ON DATABASE :"ledger_db" TO :"ledger_app";
GRANT USAGE ON SCHEMA public TO :"ledger_app";
GRANT SELECT, INSERT (id, tenant, stage, revision, body, expires_at),
      UPDATE (state, claimed_at, finished_at, result) ON push_stage TO :"ledger_app";
COMMIT;
