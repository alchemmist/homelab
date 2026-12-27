# Boardgames API staging rehearsal

This is an inactive release candidate for [Boardgames #30](https://github.com/Antropophag/my-boardgames/issues/30). The chart renders nothing by default. No Application, public route or production dependency is installed. Keep the existing `boardgames` and `boardgames-content` applications unchanged. Never add staging resources to `deploy/boardgames`.

## Prerequisites for a separate activation PR

1. Review the [application image contract](https://github.com/Antropophag/my-boardgames/blob/dcffd86ad4ffa0ff6953b76172a64f4b3ba2e5e9/api/README.md). Publish an approved build through the [Harbor workflow](../../platform/harbor/harbor.md). Verify the registry digest and scan for `homelab/boardgames-api`; a local image ID is not a registry digest.
2. Provision the dedicated `boardgames-stage` namespace, a pull-only `boardgames-pull` Secret and a disposable CloudNativePG cluster named `boardgames-stage` there. Use synthetic data only. Do not reuse the production database, credentials, DNS or ingress. Confirm the network plugin enforces policies, DNS uses the selected CoreDNS pods and no other policy broadens access.
3. Create database `boardgames` owned by the migration role. Configure `boardgames_api` without DDL or membership in that role. The database must grant no public schema creation to other users. Verify the writer service hostname against the server certificate. Put its trust chain in `boardgames-postgres-ca` under `ca.crt`.
4. Provision `boardgames-migrate-db` and `boardgames-api-db` Secrets separately. Each contains a `pg_service.conf` file with one `[boardgames]` section, staging writer `host`, `dbname`, appropriate `user` and `password`. Do not override TLS options. The non-secret SQLAlchemy URL selects psycopg; libpq reads the mounted service file and verifies the server using `PGSSLMODE=verify-full` and `PGSSLROOTCERT`. Never put credentials into Helm parameters or submit generated Secrets to Git.

## Activation and verification

Use a separate reviewed `deploy/argocd/apps/boardgames-stage.yaml` Application targeting the in-cluster `boardgames-stage` namespace, `main` of this repository, path `charts/boardgames-stage`, with the following source settings. Replace the placeholder before submitting. Leave automatic sync and pruning off for the first rehearsal.

```yaml
helm:
  valuesObject:
    enabled: true
    imageDigest: sha256:<verified-registry-digest>
```

Run `uv run --locked pytest -q tests/medium/test_boardgames_stage.py` with Helm on PATH. Validate the enabled render against the repository schemas and lint policy, not only the empty default. Resolve any review findings before activation. A bounded, non-restarting migration Job uses exit status rather than HTTP health endpoints. Do not attach API probes to the migration command.

Use a full sync of this staging application only; selective sync skips hooks. The policy runs at wave -2, the migration Sync hook at -1, then the internal API and ClusterIP at 0. Check the hook result in Argo history before relying on deployment readiness. Successful Jobs are removed. A failed Job blocks rollout; inspect sanitized diagnostics before a retry. The migration must remain idempotent on later full syncs.

From a disposable client labelled `boardgames-stage-client=smoke` in this namespace, check `http://boardgames-api:8080/healthz`, `/readyz` and `/metrics`. Verify denial for an unlabelled client. Check the observed image digest, migration revision and log redaction. Simulate database unavailability only in the disposable environment: expect readiness 503, liveness 200 and a rising 5xx count. Verify recovery and the independent public catalogue. Record the Git revision, digest and results in the issue, without credentials.

## Rollback

Revert the staging pin in Git only if the previous image and its migration hook are compatible with the current schema. Otherwise first prepare a reviewed rollback revision without the old hook. For the initial release remove the staging Application registration in Git and arrange targeted cleanup of only the staging workloads and policy after reconciliation. Disabling the chart alone does not remove existing resources with pruning off. Preserve the database and volumes. Rehearse `alembic downgrade base` separately only on a verified empty disposable database with the matching image and migration role; never make it an automatic rollback hook.
