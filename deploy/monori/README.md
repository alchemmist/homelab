# Activating native Monori SSO

**Current Socrat policy is SSO-only.** For an ingress rollback, restore the
previous listener, route or DNS state; do not change Monori authentication.
The mixed-mode activation steps below are historical and must not be replayed
against production to test failover. Use anonymous status reads, not a login.

## Historical mixed-mode activation

Use Monori front **and** back images from `2c9d0dd` or later. Its publisher
updates the Harbor digest pins; do not substitute a mutable tag. Password login
stays enabled. No ingress auth proxy, PVC modification or sync-service change.

1. From this reviewed checkout and the approved operator environment, provision
   the IdP client **before** the backend rollout:
   `cd ansible && ansible-playbook playbooks/identity-monori.yml`.
   Do not replay the identity foundation. This scoped playbook creates the
   `homelab-monori` provider, binds `homelab-owner` and the UUID-checked `antropophag` user (Monori only) before attaching it to
   the app, and writes `monori/monori-oidc` without displaying credentials.
   Keep the private `monori-client-secret` in the identity backup; never rotate
   automatically to repair a missing file. A replay must be able to read and
   match the provider secret; on drift or a masked value it stops before writing
   the Kubernetes Secret. The playbook can be safely retried.
2. Merge the chart configuration and let Argo reconcile. If the Secret was
   absent when the backend pod started, SSO stays disabled: after provisioning,
   arrange a targeted backend rollout through GitOps so it reads the Secret.
3. Check `https://auth.socrat.alchemmist.xyz/application/o/monori/.well-known/openid-configuration`
   for the exact configured issuer and `https://monori.alchemmist.xyz/api/auth/oidc/status`
   for `{"enabled":true}`. Neither check is proof of a successful browser login.
4. For an existing budget, **first** sign in with the local password, then use
   **Settings → Account → Link SSO to this account**, complete Authentik MFA,
   sign out of Monori and use **Sign in with SSO**. Verify the same accounts and
   transactions; verify an unassigned user is denied. Do not link by email or
   edit the production database. Never post tokens or authorization codes.

The original mixed-mode rollback assumed the absence of `oidc.onlyUserIds`.
It is not a fallback for the current SSO-only deployment.

## Socrat closed admission

With the SSO-only-capable backend and `oidc.onlyUserIds: [1, 3]`, only the two
prelinked budgets are admitted. Password sign-in, registration and self-linking
are unavailable. Removing the key restores mixed authentication; setting it to
an empty list blocks everyone. Disabling OIDC alone does not enable passwords.

### Placement limits for ingress acceptance (3 December 2026 UTC)

Read-only production snapshot: frontend, backend and sync were each 1/1 Ready,
all node-selected to socrat-5. Backend and sync used separate `ReadWriteOnce`
local PVs, both `Retain` with required hostname affinity to socrat-5. `Retain`
protects against automatic reclamation; it does not replicate the data or
make it mountable at NL or Moscow. The backend startup guard also requires
existing application key files and the expected Postgres schema. Do not copy
keys, run a migrator, or start a second writer to test an entrance.

CNPG `postgres/pg-common` reported two ready instances: primary `pg-common-2`
on socrat-5 (the only Ready `pg-common-rw` endpoint) and `pg-common-1` on
socrat-0. No automatic failover was exercised. A database replica alone would
not move the frontend, local application state or Authentik. If the test removes
only the other public listeners, keep these dependencies reachable and record
that fact. If it removes their sites, do not claim independent Monori service
without a separate recovery design and data-preserving acceptance.

### Schema 0022 rollout prerequisite

This migration does not create a backup or support a schema downgrade. Without a separately verified backup there is no assured restore point. Before syncing, provision the `monori-pg-migrator` Secret (`DATABASE_URL`) in namespace `monori` using the schema owner with verified TLS. Never put the credential in Git or grant the app/console schema ownership. Ensure the pinned backend contains `/app/server/postgres/0022_refunds.sql`. The transactional PreSync hook accepts 0021/0022 only. Use a full Argo application sync (selective sync skips hooks); inspect a failed Job before retry. Do not downgrade production data as an image rollback.

`monori_owner` is a NOLOGIN role. Provision a dedicated login authorized to `SET ROLE monori_owner`, not a database superuser. The Job uses the `maintenance: monori-schema` ingress peer on pg-common, distinct from the backend Service selector. Confirm the postgres-platform policy has synced before retrying a blocked PreSync.

For later releases the pinned backend image carries `/app/server/postgres/revision`
(four digits; absent on the original 0022 image). PreSync applies one numbered SQL
file per missing revision from the same image. Each file must advance `alembic_version`
by exactly one. Optional `grants/NNNN.sql` files reconcile version-specific runtime
grants on replay. The transaction rolls back on any failure. The backend init check
uses the same target. A target older than the database is rejected, not downgraded.

The stateful schema hook runs on `statefulNodeName` alongside the backend to reuse the preloaded backend digest and the same database network path. A separate reviewed migration digest still needs its own pull.

Before the stateful Sync rollout, the `monori-sync-image-cache` PreSync Job pulls the exact Sync image on the Sync node. It runs no application code and mounts no data. A failed or slow pull holds the full Argo sync before the existing single writer is stopped; do not bypass hooks with a selective Deployment sync.
