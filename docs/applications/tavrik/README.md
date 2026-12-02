# Tavrik pilot bootstrap

## Scope and delivery gate

Tavrik is a mobile photo-capture application with native corporate LDAP login,
read-only ERP/BI integration, MariaDB metadata and filesystem photo originals.
This change prepares its first deployment; it does not certify a working pilot.
Owner: Antropophag. Public hostname: `tavrik.antropophag.ru`.

The source repository is `Antropophag/tavrik`. The initial backend/frontend images
were published from `cb9b4ca393cada97a2e54f9b9b79ad1c68491be4`; paired values pin
their existing Harbor digests. Root `image` means backend; `frontend.image` means
nginx/assets. Do not enable the single-image releaser for this two-image chart.

The Application starts with **automated.enabled=false**, no deletion finalizer,
`prune=false`, `selfHeal=true`, empty Helm parameters and Git-owned release values.
Public ingress also starts disabled. A reviewed follow-up activates the service
only after the operator has satisfied the gates below. Do not manually create a
duplicate Application or use live image overrides.

## Acceptance contract

- One Recreate web Deployment contains PHP-FPM and nginx; one Recreate MariaDB
  Deployment owns its data. Published images use digest precedence over tag.
- Three independent RWO claims request photos **20Gi**, database **5Gi**, runtime
  **1Gi**. All explicitly use `local-hdd` on `socrat-5`, following the
  [HDD-first contract](../../platform/storage/storage-tiers.md). These are nominal
  directory-volume requests, not enforced quotas or an HA claim. PVCs have keep
  and Argo Prune/Delete protection. No existing volume is reused or reformatted.
- An init container migrates the database before either web process starts.
  Failed migrations block startup. Recreate avoids simultaneous old/new writers.
  Migration credentials are the app database account, never the MariaDB root
  password or corporate credentials; initial scope matches the existing app.
- Web containers run as 10001:10001, MariaDB as 999:999; root filesystems are
  read-only, capabilities dropped, privilege escalation disabled, seccomp is
  RuntimeDefault. No service-account token, host networking, hostPath or RBAC.
- Secrets are references only: the chart does not generate or overwrite them.
  The root database password is mounted only as MariaDB's environment reference.
- PHP-FPM binds loopback and has no Service. nginx is the sole web Service port.
  MariaDB is ClusterIP-only, with incoming traffic restricted to the web Pod.
- Readiness verifies DB/schema/photo storage; liveness verifies processes without
  depending on LDAP, BI or the database. Resource requests/limits and temporary
  storage limits are explicit. Logs go to stdout/stderr without request bodies.
- Ingress activation requires an exact owner host opt-in validated by the values
  schema before template rendering, and trusted HTTPS.
  nginx preserves secure transport to PHP, existing upload/body limits, assets,
  deep links and the special SAMEORIGIN policy of the success SVG. Other pages
  retain DENY, nosniff and no-referrer. Incoming forwarded headers do not override
  PHP's trusted HTTPS setting. Real client-IP forwarding is not accepted yet:
  initially login rate limiting sees the ingress peer IP, shared across clients.
- Render tests cover defaults and release values, digest/tag precedence, secret
  names, invalid public host, preserved claims and workload security. A local
  synthetic runtime smoke covers migration, health, anonymous 401, assets and
  restart persistence; it does not substitute for cluster/VPN acceptance.

## Operator prerequisites

Run offline rendering and the opt-in local smoke from this checkout:

```sh
helm lint charts/tavrik -f deploy/tavrik/values.yaml
uv run pytest -q tests/test_tavrik_chart.py
uv run python -m tests.tavrik_runtime_smoke --docker-config /private/isolated-pull-store
```

The smoke needs a local Docker engine with linux/amd64 support and an isolated
registry credential store provisioned privately for pulling the project images.
It renders the actual chart, uses synthetic credentials and uniquely named local
containers/volumes, tests negative readiness and failed/repeated migrations, then
removes only its own disposable resources. Cleanup attempts every owned resource
even after a removal times out or cannot start, reports failures by resource name
without raw command diagnostics, and preserves any original smoke exception.
Initial database startup and recreation both wait for the database health check
with a 90-second budget before proceeding to migrations or HTTP readiness.
It never uses kubectl, real corporate
endpoints, production data or the operator's default Docker login. It is not run
inside credential-free offline PR tests; record its result separately.

Confirm live socrat-5 CPU/RAM, mounted HDD identity, physical capacity and inodes;
Git configuration alone is not a capacity measurement. The nominal request is
26Gi plus bounded temporary storage and database overhead. Keep default namespace
storage selection explicit; do not silently use the cluster's default NFS class.

Create namespace `tavrik` and these Secrets privately before activation:

| Secret | Keys / purpose |
| --- | --- |
| `tavrik-harbor-pull` | kubernetes.io/dockerconfigjson, the project's pull-only robot |
| `tavrik-db` | `database`, `username`, `password`, `root-password`; database `tavrik` and username `tavrik` |
| `tavrik-app` | `APP_SECRET`, `LDAP_URL`, `LDAP_UPN_SUFFIX`, `BI_DSN`, `BI_USER`, `BI_PASSWORD` |

Keep APP_SECRET at least 32 bytes and stable across upgrades. Do not reuse the
CI robot in Kubernetes. Robot expiry/rotation is owned by Antropophag. Do not
publish exports, kubeconfigs, passwords or rendered Secret objects in the PR.

The separate Fortinet egress candidate remains unverified. It must preserve
certificate validation and affect only Tavrik's corporate connections; it must
not alter node routes or existing Socrat VPN workloads. Verify LDAP login, BI
orders and failure/reconnect behavior before opening this hostname. Check the
personal VPN account's simultaneous-session policy before attempting a second
connection. No VPN password or session is touched by this chart.

## Backup, activation and rollback

Before real production photos are admitted, select and provision an **independent
backup destination**, agree retention/RPO/RTO and restore a matching database/photo
backup into an isolated location. This PR does not invent a backup destination or
copy another service's credentials. Retain is deletion protection, not backup.

A consistent backup requires a write-stop window: stop the web Deployment through
reviewed Git values, wait for writers to terminate, dump MariaDB, copy photo
originals/receipts and runtime, and privately back up the application keys. Verify
checksums and restore into a different database/volume before resuming the pilot.
Do not treat a live uncoordinated photo copy plus a later SQL dump as a tested pair.

After storage, secrets, VPN and backup gates are accepted, enable the Application
through a reviewed change; the chart already requests one web replica, but disabled
auto-sync prevents its initial creation. Verify migrations and private readiness.
Only then enable the exact public hostname, verify public DNS and HTTP-01 routing,
trusted TLS, anonymous API rejection and authenticated capture/upload/readback on
phone and tablet. Validate pod recreation and persistence. Monitor filesystem
growth/inodes and DB readiness; local-hdd does not enforce the 20Gi photo budget.

Rollback changes **both** image references in chart/release values through Git.
It does not roll back SQL migrations. An incompatible migration needs the accepted
restore procedure. Never delete PVCs, namespaces or the Application as rollback.
This repository's ready-to-merge workflow leaves the reviewed PR for its owner;
no cross-application sync, prune, infrastructure restart or auth changes are needed.
