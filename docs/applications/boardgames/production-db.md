# Boardgames production database rehearsal

[The database chart](../../../charts/boardgames-db) is **unregistered and disabled**.
It is not a child of the public catalogue application. Do not install it manually,
point production at dev, or accept real data during rehearsal. The two retained
5 GiB volumes on distinct nodes provide replication, not an independent backup.

## Before registration

1. Review and install a compatible CloudNativePG Barman Cloud plugin separately.
   Verify the `ObjectStore` CRD, operator connectivity and sidecar pull. Check two
   eligible nodes and retained volume capacity. No plugin means no activation.
2. Obtain an independent, encrypted S3 destination outside the cluster failure
   domain. Confirm HTTPS trust, owner, cost, retention and deletion protection.
   Set `archive.endpoint` and a fresh empty `archive.destination` of the form
   `s3://bucket/boardgames-prod/archive-id` in reviewed values. Syntax validation
   does not establish independence. Do not reuse the media bucket. Provision
   `boardgames-archive-s3` with `ACCESS_KEY_ID` and `SECRET_ACCESS_KEY` scoped to
   this archive. Keep independent recovery credentials outside the cluster. The
   chart deliberately does not expire backups; approve a retention policy before
   activation that preserves the required WAL chain.
3. Create independent `kubernetes.io/basic-auth` Secrets `boardgames-prod-migrate-db`
   (`boardgames_migrator`) and `boardgames-prod-api-db` (`boardgames_api`) in
   `boardgames`, with matching `pg_service.conf` entries for database `boardgames`
   at `boardgames-pg-rw.boardgames.svc`. Do not reuse the dev helper or Secrets.
   Review who can create pods, assign labels or read Secrets in this namespace.
4. In a separate PR register only this chart as a manual Argo CD Application,
   without pruning or cascading deletion. Verify rendered manifests against the
   installed schemas and confirm the archive is empty. Sync only that Application.
   Check the policy and ObjectStore first, then both database instances, continuous
   WAL archiving, and the initial and daily base backups. Alert on archive failure,
   stale backups, storage pressure and replica lag before production use.

## Acceptance and rollback

Repeat the [TLS, access and recovery checks](api-dev.md) with production-specific
names and synthetic markers. Require a timed restore to a separate cluster using
independent credentials, verified recovery point and application reads. Verify
that the public frontend and n8n cannot reach PostgreSQL. Only the API and migration
workloads labelled `app.kubernetes.io/part-of=boardgames-prod` may be application
clients. Mount only the public CA certificate for verified TLS. Record evidence
without credentials before proposing the production API. Keep covers disabled.

If verification fails, stop before onboarding clients. Preserve the running cluster,
archive, Secrets, backup resources and volumes; do not prune or reset the archive.
Revert only the registration after confirming resource retention with the operator.

## Internal API candidate

The [production API chart](../../../charts/boardgames-api) is disabled and not
registered with Argo CD. It pins the image rehearsed in dev but has an independent
release lifecycle. After recovery acceptance, copy only the public `ca.crt` into
`boardgames-prod-postgres-ca`. Check both role Secrets against the writer hostname
and confirm the live digest matches the reviewed release. Register the API as a
separate manual application in `boardgames`. A full sync installs network policy,
then runs `alembic upgrade head` before starting one Recreate replica. Do not retry
an uncertain migration without checking hook history and `alembic_version`.

From a disposable client labelled `boardgames-prod-client=smoke`, verify `/healthz`,
`/readyz` and `/metrics` on `http://boardgames-api:8080`. Verify an unrelated pod
cannot reach either the API or PostgreSQL. Remove the smoke client. No public
route, n8n access, writer identity or cover routes are enabled. Roll back only to a
schema-compatible digest; preserve data and never downgrade automatically.
