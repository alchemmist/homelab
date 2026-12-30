# Boardgames production database and internal API

The operator chose **no database backups** for Boardgames. There is no base backup,
remote WAL archive, point-in-time recovery or restore guarantee. Two retained 5 GiB
volumes on separate nodes provide replication only. A deletion can propagate to both
copies. Do not rely on the proposed recovery objectives in the dev rehearsal.
Keep real user enrollment blocked pending a separate data risk decision. This policy
does not change any other database or existing archive. RustFS is for covers only.

## Manual bootstrap

Both Applications are manual, with no pruning or cascading finalizer. The charts
remain disabled by default; their individual release values enable them only in
`boardgames`. Never sync the parent or public catalogue to bootstrap the API.

1. Verify CNPG, two schedulable nodes with retained volume capacity, namespace
   access and absence of conflicting resources. For a fresh install create distinct
   basic-auth Secrets `boardgames-prod-migrate-db` and `boardgames-prod-api-db`
   with `username`, `password` and matching `pg_service.conf` for service
   `boardgames`, database `boardgames`, host `boardgames-pg-rw.boardgames.svc`.
   Use roles `boardgames_migrator` and `boardgames_api` respectively. Do not
   regenerate existing Secrets or reuse dev credentials.
2. Sync only `boardgames-db` without prune. Confirm the ingress policy, primary,
   streaming replica on a distinct node, both PVCs and role reconciliation.
   Copy only `ca.crt` from `boardgames-pg-ca` to `boardgames-prod-postgres-ca`.
3. Repeat the [database privilege and verified TLS checks](api-dev.md) using the
   production identities. Verify denial for unrelated clients and review the pinned
   release before syncing `boardgames-api`. Stop on any failed gate. Never reset
   a cluster, Secret or PVC to recover from a failed rollout.

## Internal API

The [production API chart](../../../charts/boardgames-api) has a separate release
pin. Confirm the live digest matches the reviewed release. A full sync installs network policy,
then runs `alembic upgrade head` before starting one Recreate replica. Do not retry
an uncertain migration without checking hook history and `alembic_version`.

From a disposable client labelled `boardgames-prod-client=smoke`, verify `/healthz`,
`/readyz` and `/metrics` on `http://boardgames-api:8080`. Verify an unrelated pod
cannot reach either the API or PostgreSQL. Remove the smoke client. No public
route, n8n access, writer identity or cover routes are enabled. Roll back only to a
schema-compatible digest; preserve data and never downgrade automatically.
