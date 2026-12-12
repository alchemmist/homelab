# Tavrik pilot on MariaDB common

Tavrik uses native corporate LDAP login, read-only ERP/BI integration, filesystem
photos and its own database in the existing `mariadb-common` service. Owner:
Antropophag. Host: `tavrik.antropophag.ru`. This PR prepares the pilot; it does not
certify live VPN access, backup/restore or user acceptance.

## Delivery and acceptance contract

- `charts/tavrik` deploys one Recreate web Pod with PHP-FPM and nginx, and no
  bundled database, database Service or database PVC. Two retained RWO claims on
  `local-hdd`, pinned to `socrat-5`, hold photos (20Gi) and runtime (1Gi). These
  directory-volume requests are not quotas or HA. Confirm capacity and inodes.
- The backend and frontend use existing Harbor digest pins, paired between chart
  and release values. Root `image` means backend; `frontend.image` means nginx.
  The application workflow promotes both digest pins atomically with the multi-image releaser.
- Web and migration containers run as 10001:10001, read-only rootfs, drop ALL,
  RuntimeDefault seccomp, no privilege escalation or service-account token.
  Writable temporary mounts have explicit bounds; requests/limits are set.
- A separate Argo PreSync Job performs migrations with `tavrik_migrator`; a failed
  Job blocks the application sync. No DDL credential enters the web Pod, including
  init containers. The Job uses disposable runtime storage, not the photo claims.
  Do not bypass the hook with selective sync. Failed hooks retain diagnostics;
  successful hooks may be removed. Repeated migrations must be idempotent.
- Runtime uses `tavrik_app` with SELECT/INSERT/UPDATE/DELETE on `tavrik.*` only.
  Migration adds CREATE/ALTER/DROP/INDEX/REFERENCES on the same database, never
  global privileges or GRANT OPTION. No human SQL reader is provisioned here.
- Both clients connect to
  `mariadb-common-primary.mariadb.svc.cluster.local:3306`, verify the public CA and
  server hostname through PDO, and do not silently downgrade TLS. Readiness uses
  DB/schema/photo storage; liveness remains independent of DB, LDAP and BI.
- PHP-FPM remains loopback-only, nginx is the sole internal HTTP Service. Public
  HTTPS ingress is enabled and Application auto-sync follows main. Ingress requires
  the exact host opt-in and trusted HTTPS; secure cookies, upload limits, assets,
  deep links and response security headers remain unchanged. Forwarded-for is
  cleared: login rate limiting initially shares the ingress peer IP.
- The web NetworkPolicy admits TCP 8080 only from Traefik pods
  (`app.kubernetes.io/name=traefik`) in namespace `kube-system`, with both selectors
  in the same peer. This remains true with public ingress disabled. For initial
  private checks, use an operator-authorized port-forward; arbitrary probe pods
  and unrelated namespaces are not admitted by this policy.

## Tenant resources and merge effect

`deploy/platform/mariadb-platform/tenants/tavrik.yaml` is owned by the existing
recursive **auto-syncing** `mariadb-platform` Application. Merging this PR creates
an empty Database, two TLS-only Users, scoped Grants and a targeted NetworkPolicy;
this tenant provisioning is active even while the Tavrik Application is inactive.
No new MariaDB CR, operator, root credential, public SQL endpoint or replica is
created. Existing platform/internal replication networking stays unchanged.

SQL resources use `cleanupPolicy: Skip` and Argo Prune/Delete protection. Removing
Git objects is not database retirement or access revocation: explicitly revoke SQL
privileges and retire data through the platform procedure. See the
[common service runbook](../../data/mariadb/common.md).

Before merge, the operator privately prepares password Secrets in namespace
`mariadb`: `tavrik-db` and `tavrik-db-migration`, each with key `password`. Each
account gets an independent random password. Deliver matching copies into
namespace `tavrik`, without the operator's root Secret. No password is committed.
The initial DB planning allowance is 5Gi, not a reservation or quota; growth must
be measured during the pilot. No fixed RPO/RTO is claimed for this asynchronous
service. Independent backup and restore acceptance remain prerequisites for real
production photos, as described below.

Before activating Tavrik, prepare namespace-scoped configuration:

| Resource | Purpose |
| --- | --- |
| Secret `tavrik-harbor-pull` | project's pull-only registry robot |
| Secret `tavrik-db` | runtime account password only |
| Secret `tavrik-db-migration` | migration account password only, never in web Pod |
| ConfigMap `tavrik-db-ca` | key `ca.crt`: only the public CA from `mariadb-common-ca-bundle` |
| Secret `tavrik-app-vpn` (active), `tavrik-app` (pre-VPN rollback) | `APP_SECRET`, `LDAP_URL`, `LDAP_UPN_SUFFIX`, `BI_DSN`, `BI_USER`, `BI_PASSWORD` |

The web Pod also uses `tavrik-vpn` for the corporate sidecar. See the [VPN runbook: rollout, known failures and live checks](vpn.md#release-and-incident-checklist).

Keep APP_SECRET at least 32 bytes and stable. Antropophag owns robot expiry and
rotation. Do not publish exports, kubeconfigs, passwords or rendered Secrets.
The tenant NetworkPolicy admits TCP 3306 only from namespace `tavrik` AND pods
with instance `tavrik` and component `web` or `migration`. It does not replace the
platform's internal ingress rule. The app does not introduce global routing or
VPN changes. Verify corporate certificate trust and the personal VPN account's
session policy before establishing another connection.

## Verification

```sh
helm lint charts/tavrik -f deploy/tavrik/values.yaml
uv run pytest -q tests/medium/test_tavrik_chart.py
uv run python -m tests.support.tavrik_runtime_smoke --docker-config /private/isolated-pull-store
```

The manual smoke uses disposable local Docker resources and synthetic credentials,
not the common server or corporate endpoints. It explicitly renders VPN disabled,
plain LDAP disabled and the synthetic `tavrik-app` Secret; production VPN acceptance
is separate (see [the VPN pilot](vpn.md)). Its standalone TLS MariaDB is only
a test fixture, never a deployment. It tests actual rendered web/migration clients,
valid CA/hostname, wrong CA/hostname rejection, DML versus DDL/foreign-database
denial, repeated and failed migrations, assets/401, readiness/liveness failures,
and data/photo persistence. It removes only its own resources, continues cleanup
after individual failures and does not print private command diagnostics. Success
is reported only after both checks and cleanup succeed. Failed container, volume
or network removal fails an otherwise successful run; an earlier check exception
is preserved if cleanup also fails.

In Socrat, check Database/User/Grant Ready, then connect from the actual allowed
pods. Check DATABASE(), CURRENT_USER(), @@read_only, Ssl_version and SHOW GRANTS;
exercise an allowed operation and denied DDL/foreign-database operation using the
runtime identity. Verify migration completion before normal traffic. A Ready CR
alone does not demonstrate TLS, networking or credentials from another namespace.

## Backup, activation and rollback

PreSync runs before the existing web Deployment is replaced. Recreate does not
stop old writers before this hook. Ordinary updates must use migrations compatible
with the running version. For an incompatible migration, first complete a separate
sync setting `replicaCount: 0` while retaining the OLD image/schema, verify all
writers have stopped and take the agreed backup; only then sync the new migration
with web replicas still zero, validate it and resume web through another reviewed
change. Combining a new image and `replicaCount: 0` in one commit does not establish
this ordering. The first empty-database bootstrap has no previous writers.

The common service currently provides asynchronous replication, without a tested
independent scheduled backup, restore rehearsal or PITR. Agree retention/RPO/RTO,
choose an independent destination and restore an isolated matching database/photo
backup before admitting real data. A consistent application backup requires a
write-stop window, a coordinated database dump and photo/runtime copy, and private
preservation of the application keys. Replication and PVC Retain are not backups.

After storage, secrets, TLS, migrations, VPN and recovery are accepted, enable the
Application through reviewed Git. Verify private health first, then enable ingress
and validate public DNS, trusted HTTPS, anonymous rejection, LDAP login and mobile
capture/upload/readback. Do not claim a working pilot based on a Healthy Pod.

Rollback changes both image references in Git; it does not undo SQL migrations.
An incompatible schema change needs the accepted restore procedure. Do not delete
namespace, claims, Database/User/Grant resources or the Application as rollback.

## Continuous delivery activation

After the first successful rollout, enable automatic reconciliation for Tavrik
only. The application workflow publishes both images after its required checks,
then calls the pinned multi-image deploy-to-socrat action once with `images`
keys `image` (backend) and `frontend` (frontend.image). Both values files are
updated in one Git commit; no image override or direct CI-to-cluster operation
is introduced. The write deploy key remains an Actions secret in the trusted
application repository. A missing key fails promotion after image publication.

Acceptance: Tavrik follows main automatically with selfHeal enabled, prune false,
no cascading finalizer, and no Helm parameter overrides. Keep the existing image
pins, database credentials, storage and public hostname unchanged in this
activation change. Automatic reconciliation does not establish VPN/LDAP/BI or
backup/restore acceptance. Schema changes must still follow the migration
compatibility and coordinated rollback rules above.

## Test SMB storage

The optional [test SMB share](smb.md) runs inside this Application with its own
retained volume. It does not switch the existing photo-storage backend.
