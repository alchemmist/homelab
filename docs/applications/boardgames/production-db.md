# Boardgames on pg-common

Production uses database `boardgames` on the existing `pg-common` CNPG cluster
in `postgres`. Connect only through `pg-common-rw.postgres.svc.cluster.local:5432`
with `sslmode=verify-full` and the public `ca.crt` in `boardgames/pg-common-ca`.
The disposable dev database remains isolated. There is no independent backup or
PITR. Replication does not protect against accidental deletion.

## Identities and network

The [platform chart](../../../charts/postgres-platform/templates/clusters.yaml)
manages the restricted `boardgames_api` and owner `boardgames_migrator` logins.
For each role keep a basic-auth Secret `boardgames-common-api` or
`boardgames-common-migrator` in `postgres` and a matching Secret of the same name
in `boardgames` containing only `pg_service.conf` with service name `boardgames`.
Keep passwords out of Git and logs. Coordinate rotation of both copies and test
fresh TLS connections. Never give the owner login to the runtime pod.

The database must be owned by `boardgames_migrator`, with PUBLIC database access
revoked. Grant the runtime CONNECT and public schema USAGE, never database or
schema CREATE or membership in the owner. Verify migration-specific grants after
each release. Common HBA rejects non-TLS and other database targets for both
logins. The application policy permits DNS and the common primary only; the
matching PostgreSQL policy selects production API and migration pods only.
No pgAdmin user access is enabled by registration.

## Cutover and verification

The initial dedicated source had no user relations, only the Alembic version
marker at `0001`. Reproduce that revision with the pinned migration hook on the
empty target. This is not a data migration procedure for populated databases.
Use one manual full sync of `boardgames-api` without prune. Check hook history,
revision, owner, streaming replica, TLS, API readiness and restricted access before
retiring the old source. If anything differs, stop and retain both sources.
After writes begin do not switch databases without reconciling changes.

Check `/healthz`, `/readyz` and `/metrics` on `http://boardgames-api:8080` from
an ephemeral `boardgames-prod-client=smoke` pod. Verify an unrelated client cannot
reach the API or database. Remove test pods after checks. No public API ingress,
cover writer or n8n access is enabled by this release.
