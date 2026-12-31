# Boardgames API dev rehearsal

The [dev API Application](../../../deploy/argocd/apps/boardgames-dev.yaml) registers the internal service for [Boardgames #30](https://github.com/Antropophag/my-boardgames/issues/30). Only the namespace reconciles automatically. Both database and API require a manual sync. Expect the new API to be OutOfSync until the first approved rollout. Registration alone does not run migrations, create an ingress or connect any production system. Keep the existing `boardgames` and `boardgames-content` applications unchanged. Never add dev resources to `deploy/boardgames`.

The [existing-account OIDC pilot](oidc-pilot.md) is prepared separately and inactive. The internal dev API pins the [rehearsed source](https://github.com/Antropophag/my-boardgames/tree/6a0b32e8ec98bc6a41c5e5d09b63547ba4482284/api) through schema `0004` independently of login. This release intentionally keeps the pilot, cover publisher and all guest access off. Do not run the old `0001` image’s migration hook against the upgraded database.

## Isolation and recovery gate

For [Boardgames #29](https://github.com/Antropophag/my-boardgames/issues/29) and [rollout step 1.1](https://github.com/Antropophag/my-boardgames/issues/43), keep all rehearsals synthetic. Neither a local restore nor a healthy Argo application authorizes user data. Require both the access test and an independent restore of the intended backup chain before accepting any user records. This gate does not register the API or enable covers.

### Ownership and access

- The `my-boardgames` maintainer owns the image, schema, minimum runtime grants, application authorization and compatibility checks. The homelab operator owns GitOps registration, network policy, CNPG, backup storage and recovery. The identity administrator owns guest enrollment, application bindings and revocation. Record their sign-off separately.
- The database operator provisions and rotates distinct migration and runtime Secrets per environment. Only the migration Job gets the database owner login; only the API gets the restricted runtime login. CNPG manages the database side of both credentials. Keep superuser access with the database operator. Keep archive credentials and recovery keys under operator control, separate from the application and cover bucket. No guest, browser, web server or automation worker gets a database login.
- Allow database traffic only from the matching API and migration workloads, plus required CNPG management and replication paths. Check the effective union of policies. From an approved smoke client confirm API access but no direct database connection; repeat from an unrelated workload and require denial of both. Check a permitted connection as a positive control. A timeout without a working control is inconclusive. Do not expose the database through ingress or shared pgAdmin.
- Before issuing invitations, inventory effective group grants, default external-user policies and direct application bindings with the identity administrator. If shared enrollment grants unrelated access (including Wishlist), stop and use a separately scoped identity provider or correct the bindings through review. Do not change global defaults for this test.
- Have the invited tester use a fresh session and a synthetic account with only the proposed Boardgames entitlement. Confirm access to a protected Boardgames resource, not just the public catalogue. For every other application in the inventory verify denial of protected access via its direct URL and any native login path, not merely absence from the portal. A public landing page or login redirect is not proof. Verify no privileged roles or unrelated sessions are issued. Revoke the test grant and verify denial after session invalidation. Missing protected endpoints, untested paths or unexpected grants leave the gate open.

### Recovery drill

Dev is disposable. Proposed production objectives, pending operator and application owner approval: **RPO 24 hours**, **RTO 4 hours**. Require daily encrypted backups with continuous WAL archival to independent storage, at least seven days of recoverable history, monitored archive failures and an alert before the latest recoverable point is 24 hours old. Retained volumes are not backups. These controls are requirements, not deployed resources.

1. On a synthetic source matching the intended release, record UTC time, image digest, schema revision and expected grants. Commit a uniquely identifiable synthetic marker before the recovery point. Confirm backup completion and WAL coverage, then commit a distinguishable later marker. Keep the source online and unchanged thereafter.
2. Start the recovery clock at simulated incident declaration. Have the operator provision a fresh isolated cluster with separate storage, no public route, no production clients and read-only access to the selected archive. Verify source and target identities differ. Restore the base backup and replay WAL to the chosen point between commits. Never restore over the source, reuse its archive writer or repoint the live service.
3. Verify the first marker is present, the later one absent and both still exist on the source. Compare schema revision, row counts at the recovery point and ownership. Reconcile isolated credentials and rerun the privilege gate below. Confirm runtime reads succeed and runtime DDL fails. With the matching image and verified TLS, check readiness and a representative application read against the restored database before stopping the clock.
4. Measure RPO from incident time back to the last verified recovered commit and RTO through successful application verification. Stop on any mismatch, missed target or missing evidence. Preserve the source and archive; isolate the failed target for operator review. Repeat after changing the backup chain or access model.

Report only the revision, environment class, UTC window, measured recovery intervals, pass/fail by control and outstanding blockers in the issue. Keep account identifiers, URLs with tokens, raw logs, archive locations and records out of public evidence. A logical dump into another instance can check schema and grants locally but does not exercise WAL replay, backup independence or the recovery objectives.

## Prerequisites before the first API sync

1. Review [the API workflow](https://github.com/Antropophag/my-boardgames/pull/40). On qualifying main pushes it publishes the rehearsed image to `ghcr.io/antropophag/my-boardgames-api` with the repository token, then records `imageDigest` and `sourceCommit` in `api-dev:release.json`. Verify the first registry digest, source revision, package access and scan before activation. Restrict changes to main, the workflow, package and release branch to trusted publishers. A publisher can select code that runs with dev migration privileges.
2. Verify the dedicated `boardgames-dev` namespace and prepare a disposable CloudNativePG cluster named `boardgames-dev` there. The GHCR package is public. Verify anonymous pull by digest from the target environment before API activation. If that fails, stop rather than reusing production credentials. Use synthetic data only. Do not reuse the production database, credentials, DNS or ingress. Confirm the network plugin enforces policies, DNS uses the selected CoreDNS pods and no other policy broadens access.
3. Create database `boardgames` owned by the migration role. Configure `boardgames_api` without DDL or membership in that role. The database must grant no public schema creation to other users. Verify the writer service hostname against the server certificate. Put its trust chain in `boardgames-postgres-ca` under `ca.crt`.
4. Provision `boardgames-migrate-db` and `boardgames-api-db` Secrets separately. Each contains a `pg_service.conf` file with one `[boardgames]` section, dev writer `host`, `dbname`, appropriate `user` and `password`. Do not override TLS options. The non-secret SQLAlchemy URL selects psycopg; libpq reads the mounted service file and verifies the server using `PGSSLMODE=verify-full` and `PGSSLROOTCERT`. Never put credentials into Helm parameters or submit generated Secrets to Git.

## Database and registry bootstrap

After root reconciliation confirm [boardgames-dev-namespace](../../../deploy/argocd/apps/boardgames-dev-namespace.yaml) created only the retained namespace. Expect [boardgames-dev-database](../../../deploy/argocd/apps/boardgames-dev-database.yaml) to be OutOfSync until its first manual sync. It targets only [the database directory](../../../deploy/boardgames-dev/database), with no automated pruning or cascading finalizer. Do not register its parent: the API uses a separate Helm source. Verify the CNPG operator watches this namespace and `pg-local-retain` has capacity. This single-instance database has no HA or backup guarantee and must not hold user data.

Before the first database sync, use an authorized operator context. The following is **create-only** for an empty namespace. Verify that neither database Secret exists first. Stop on any error; never regenerate a pair to repair a partial operation. Preserve the private directory until both roles have been verified and the credentials have been secured under the operator's secret handling policy.

```bash
set -eu
: "${DEV_CONTEXT:?select the approved context}"
dev() { kubectl --context "$DEV_CONTEXT" -n boardgames-dev "$@"; }
creds=$(bash scripts/boardgames/dev-credentials.sh)
for role in migrate api; do
  name="boardgames-$role-db"
  dev create secret generic "$name" --type=kubernetes.io/basic-auth --from-file="$creds/$name"
done
```

The helper generates independent passwords offline in a private temporary directory and prints only its path. CNPG reads the `username` and `password` keys; libpq uses the matching service file. Once both Secrets are present, manually sync only `boardgames-dev-database` without pruning. The database policy precedes bootstrap. After sync verify `boardgames-dev-rw` and managed role reconciliation before starting migrations. Copy only the public `ca.crt` from the generated `boardgames-dev-ca` Secret into `boardgames-postgres-ca`; never copy the signing key. Test hostname validation, wrong-CA rejection, migration ownership and denial of API DDL. Keep the retained PVC and all role Secrets during rollback. This disposable database is outside the shared pgAdmin catalog; do not grant any shared users access.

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

Follow the [cluster delivery contract](../../platform/delivery/cluster-deploy.md): a single Application in the default project, empty Helm parameters and [local release values](../../../deploy/boardgames-dev/values.yaml). The initial public GHCR pin was generated from `api-dev:release.json` with the [release action's updater](https://github.com/alchemmist/deploy-to-socrat/blob/881b4d9513ed3cd140926201118770c29ed68597/deploy.py). Chart defaults remain disabled. The release values opt in for this namespace only. The API and migration use the same immutable digest. Do not grant the public repository a write key to homelab.

The external release feed is evidence, not an Argo source. Later builds do not change the desired version here. Keep automatic sync off until the first rehearsal, a trusted release path and rollback have been reviewed. Do not enable the cover publisher or mount production credentials. Confirm the database checks above, record target pull and scan evidence, and compare the rendered digest with the approved release before syncing `boardgames-dev`.

Run `uv run --locked pytest -q tests/medium/test_boardgames_dev.py` with Helm on PATH. Validate the enabled render against the repository schemas and lint policy, not only the empty default. Resolve any review findings before activation. A bounded, non-restarting migration Job uses exit status rather than HTTP health endpoints. Do not attach API probes to the migration command.

Use a full sync of this dev application only; selective sync skips hooks. The policy runs at wave -2, the migration Sync hook at -1, then the internal API and ClusterIP at 0. Check the hook result in Argo history before relying on deployment readiness. Successful Jobs are removed. A failed Job blocks rollout; inspect sanitized diagnostics before a retry. The migration must remain idempotent on later full syncs.

From a disposable client labelled `boardgames-dev-client=smoke` in this namespace, check `http://boardgames-api:8080/healthz`, `/readyz` and `/metrics`. Verify denial for an unlabelled client. Check the observed image digest, migration revision and log redaction. Simulate database unavailability only in the disposable environment: expect readiness 503, liveness 200 and a rising 5xx count. Verify recovery and the independent public catalogue. Record the Git revision, digest and results in the issue, without credentials.

## Rollback

For bootstrap rollback, revert only the two dev registrations in Git. Neither has a cascading finalizer. Leave the namespace, database, Secrets and retained storage intact. Before any cleanup, confirm ownership with the operator.

For API rollback, revert the release pin in both homelab values files only if the previous image and its migration hook are compatible with the current schema. Otherwise first prepare a reviewed rollback revision without the old hook. For the initial release remove the dev Application registration in Git and arrange targeted cleanup of only the dev workloads and policy after reconciliation. Disabling the chart alone does not remove existing resources with pruning off. Preserve the database and volumes. Rehearse `alembic downgrade base` separately only on a verified empty disposable database with the matching image and migration role; never make it an automatic rollback hook.
