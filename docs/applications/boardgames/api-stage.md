# Boardgames API staging rehearsal

This is an inactive release candidate for [Boardgames #30](https://github.com/Antropophag/my-boardgames/issues/30). The chart renders nothing by default. The [ApplicationSet candidate](../../../deploy/boardgames-stage/application-set.yaml) is outside the root application's watched directory. No Application, public route or production dependency is installed. Keep the existing `boardgames` and `boardgames-content` applications unchanged. Never add staging resources to `deploy/boardgames`.

## Prerequisites for a separate activation PR

1. Review [the API workflow](https://github.com/Antropophag/my-boardgames/pull/40). On qualifying main pushes it publishes the rehearsed image to `ghcr.io/antropophag/my-boardgames-api` with the repository token, then records `imageDigest` and `sourceCommit` in `api-stage:release.json`. Verify the first registry digest, source revision, package access and scan before activation. Restrict changes to main, the workflow, package and release branch to trusted publishers. A publisher can select code that runs with staging migration privileges.
2. Provision the dedicated `boardgames-stage` namespace, a pull-only `boardgames-api-ghcr` registry Secret scoped to the API package and a disposable CloudNativePG cluster named `boardgames-stage` there. Use synthetic data only. Do not reuse the production database, credentials, DNS or ingress. Confirm the network plugin enforces policies, DNS uses the selected CoreDNS pods and no other policy broadens access.
3. Create database `boardgames` owned by the migration role. Configure `boardgames_api` without DDL or membership in that role. The database must grant no public schema creation to other users. Verify the writer service hostname against the server certificate. Put its trust chain in `boardgames-postgres-ca` under `ca.crt`.
4. Provision `boardgames-migrate-db` and `boardgames-api-db` Secrets separately. Each contains a `pg_service.conf` file with one `[boardgames]` section, staging writer `host`, `dbname`, appropriate `user` and `password`. Do not override TLS options. The non-secret SQLAlchemy URL selects psycopg; libpq reads the mounted service file and verifies the server using `PGSSLMODE=verify-full` and `PGSSLROOTCERT`. Never put credentials into Helm parameters or submit generated Secrets to Git.

## Database and registry bootstrap

Use a separate reviewed infrastructure change to create the staging namespace and register only [the database directory](../../../deploy/boardgames-stage/database) as an Argo CD directory Application with manual sync, pruning disabled and no cascading finalizer. Do not register its parent: the ApplicationSet is a later release step. Verify the CNPG operator watches this namespace and `pg-local-retain` has capacity. This single-instance database has no HA or backup guarantee and must not hold user data.

Before the first database sync, use an authorized operator context and an existing protected Docker config containing only a GHCR pull identity for this package. The following is **create-only** for an empty namespace. Verify that none of the three target Secrets exists first. Stop on any error; never regenerate a pair to repair a partial operation. Preserve the private directory until both roles have been verified and the credentials have been secured under the operator's secret handling policy.

```bash
set -eu
: "${STAGE_CONTEXT:?select the approved context}" "${GHCR_PULL_CONFIG:?private Docker config file}"
stage() { kubectl --context "$STAGE_CONTEXT" -n boardgames-stage "$@"; }
creds=$(bash scripts/boardgames/stage-credentials.sh)
for role in migrate api; do
  name="boardgames-$role-db"
  stage create secret generic "$name" --type=kubernetes.io/basic-auth --from-file="$creds/$name"
done
stage create secret generic boardgames-api-ghcr --type=kubernetes.io/dockerconfigjson \
  --from-file=".dockerconfigjson=$GHCR_PULL_CONFIG"
```

The helper generates independent passwords offline in a private temporary directory and prints only its path. CNPG reads the `username` and `password` keys; libpq uses the matching service file. The database policy precedes bootstrap. After sync verify `boardgames-stage-rw` and managed role reconciliation before starting migrations. Copy only the public `ca.crt` from the generated `boardgames-stage-ca` Secret into `boardgames-postgres-ca`; never copy the signing key. Test hostname validation, wrong-CA rejection, migration ownership and denial of API DDL. Keep the retained PVC and all role Secrets during rollback. This disposable database is outside the shared pgAdmin catalog; do not grant any shared users access.

### Database privilege gate

CNPG [prepends fixed local and replication rules](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.2/docs/src/postgresql_conf.md#L382-L395) before the two application rules. The [operator schema](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.2/config/crd/bases/postgresql.cnpg.io_clusters.yaml#L1729-L1735) specifies that `postInitApplicationSQL` runs as a superuser in the application database. The bootstrap owner need not be the literal schema owner: PostgreSQL 18 uses `pg_database_owner` for `public` on fresh databases.

Before enabling the API, have the database operator inspect the effective `pg_hba_file_rules` in rule order for parse errors, peer and streaming entries before application rules, and the TLS allow before the reject. Verify both logins can connect over verified TLS and cannot connect over plaintext. In `boardgames`, require the following query to return `true` after role reconciliation; stop on missing objects, errors or a false result. Do not grant the API membership in the owner role.

```sql
SELECT current_database() = 'boardgames'
   AND has_schema_privilege('boardgames_migrator', 'public', 'CREATE')
   AND NOT has_schema_privilege('boardgames_api', 'public', 'CREATE')
   AND NOT has_database_privilege('boardgames_api', 'boardgames', 'CREATE')
   AND NOT pg_has_role('boardgames_api', 'boardgames_migrator', 'MEMBER');
```

## Activation and verification

Verify the ApplicationSet controller is enabled and can read the public release branch. The Git files generator accepts only a SHA-256 digest as a dynamic parameter; chart, namespace, registry and workload names remain controlled by this repository. No cross-repository write key, CI access to the cluster or changes to `boardgames-content` are required.

For activation, move the candidate into `deploy/argocd/apps` in a separately reviewed PR, initially removing `template.spec.syncPolicy.automated` for a manual first sync. Check generated resources and complete the rehearsal before restoring the candidate's automated policy. After activation each release commit changes the generated Application pin and triggers a full sync without automated pruning. Do not register a second Application with the same name.

Run `uv run --locked pytest -q tests/medium/test_boardgames_stage.py` with Helm on PATH. Validate the enabled render against the repository schemas and lint policy, not only the empty default. Resolve any review findings before activation. A bounded, non-restarting migration Job uses exit status rather than HTTP health endpoints. Do not attach API probes to the migration command.

Use a full sync of this staging application only; selective sync skips hooks. The policy runs at wave -2, the migration Sync hook at -1, then the internal API and ClusterIP at 0. Check the hook result in Argo history before relying on deployment readiness. Successful Jobs are removed. A failed Job blocks rollout; inspect sanitized diagnostics before a retry. The migration must remain idempotent on later full syncs.

From a disposable client labelled `boardgames-stage-client=smoke` in this namespace, check `http://boardgames-api:8080/healthz`, `/readyz` and `/metrics`. Verify denial for an unlabelled client. Check the observed image digest, migration revision and log redaction. Simulate database unavailability only in the disposable environment: expect readiness 503, liveness 200 and a rising 5xx count. Verify recovery and the independent public catalogue. Record the Git revision, digest and results in the issue, without credentials.

## Rollback

Pause the publisher and revert the digest-only release commit on `api-stage` only if the previous image and its migration hook are compatible with the current schema. Otherwise first prepare a reviewed rollback revision without the old hook. For the initial release remove the staging Application registration in Git and arrange targeted cleanup of only the staging workloads and policy after reconciliation. Disabling the chart alone does not remove existing resources with pruning off. Preserve the database and volumes. Rehearse `alembic downgrade base` separately only on a verified empty disposable database with the matching image and migration role; never make it an automatic rollback hook.
