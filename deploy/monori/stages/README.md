# Monori release-stage activation

`monori-foundation` creates three isolated namespaces and a single-instance
Dev database. `monori-dev` owns its Traefik Ingress and HTTP-01 certificate.
Only the gated frontend on port 8001 accepts traffic from Traefik. The internal
SPA port 8000 is not a public backend. Only `/revision.txt` is anonymous.
All other requests require the dedicated host-only `__Host-monori_dev` cookie
(Secure, HttpOnly, SameSite=Strict, Path=/, no Domain), independent of native
application login. Never put it in a URL, a trace or a cross-origin header.
The frontend strips cookies before proxying. The namespace Secret
`monori-dev-gate` supplies the required nginx access check; absent Secret means
no new frontend pod can start. Rotate via a new reviewed gate version and
verify both denial and admission on every replacement replica. Do not remove
access controls to troubleshoot a browser test. When withdrawing ingress,
verify removal separately because the application does not auto-prune. Both applications are registered under `deploy/argocd/apps/`.
Prestable auto-syncs with pruning disabled. While `internalOnly: true` the slot
is parked: all three deployments have **zero** replicas, no Ingress, no egress
exceptions and no schema hook. The chart owns `monori-prestable-tls` independently
of application ingress, so cert-manager can issue and renew the certificate before
activation. Only Traefik can reach temporary HTTP-01 solver pods on port 8089. Synced is not evidence that a release is running.
Use the reviewed first promotion to replace all pins and set `internalOnly: false`
together after the prerequisites below. Keep the foundation default-deny policy.
Before activation, verify that cluster DNS resolves the issuer hostname to the
permitted Traefik route and that HTTPS discovery succeeds with certificate
verification. Keep the slot parked if this fails. Do not pin a Pod host alias.
Only the API may reach the pg-common primary and the public issuer endpoint for OIDC; the connector
has no outbound access. Fresh stage volumes use application-generated keys, never
the production key files. Production still requires existing keys at startup.
The chart renders three workloads with the same immutable
pins. Each stage has its own namespace, ingress, TLS, service account, claims,
application keys and secret references. The initial pins are a rendering
baseline, not proof of a release. Update all three from one verified manifest.

## Dev

Provision `monori-dev` and dedicated retained `monori-dev-back` and
`monori-dev-sync` claims with fresh application keys. Set up a dedicated
`monori_dev` database on ledger-dev with synthetic data, the existing owner,
migrator, application and console privilege model, verified TLS and an explicit
inbound policy for the Dev API and schema job only. Verify the roles cannot
connect to any real ledger. Do not copy production credentials. Bootstrap a
supported schema and synthetic reviewer ledger once; never replay bootstrap
on rollout. The Dev-only hook initializes a pristine database once, refuses an unknown
nonempty schema, then uses the shared migrator. It rejects a different
DB or cluster and never downgrades. If Dev is ahead, keep its data and roll
forward with a compatible image; do not rewrite the schema marker.

Before first sync install network restrictions independently of any PreSync
hook, set disk/connection limits for the database, and verify edge quotas and
rate limiting. The chart's namespace quota is **not** a PostgreSQL storage limit.
Verify DNS, HTTP routing, TLS, image pull, `pg-common-ca` (stage-local CA bundle),
`monori-postgres`, `monori-pg-migrator`, and `monori-dev-env` in this namespace.
Prove external bank access is denied and that Dev has no production secrets.

## Prestable

**All edits are real.** Do not expose this host or supply database access until
shared-write approval, two-version compatibility, isolated
SSO and an audited single sync owner are complete. Provision the dedicated
`socrat-monori-prestable` OIDC client, callback and separate secret. Use exactly the production SSO admission policy, without any additional
operator or developer role. The shared `charts/monori/files/sso-admission.json`
must match production `oidc.issuer` and `oidc.onlyUserIds`. Review changes to
both in the same commit. Never override IDs in stage values. The dedicated
client secret is required. Before exposure compare the running admission
sets. Authentik uses per-provider issuers. Require the dedicated
`/application/o/monori-prestable/` issuer and verify identical hashed user ID
subjects for existing linked identities. The backend must validate the stage
token with its own issuer, audience and JWKS before resolving the subject
against the production links. Older builds without this lookup must not ship. Reject unmapped identities; never link by email,
enable passwords or allow registration to compensate for a different subject.
Use dedicated claims. The chart never runs a Prestable schema job. It requires
the target revision to be present already. Do not copy the production sync
volume, start a duplicate worker against live state or run Playwright here.
Require a backend with `MONORI_CONNECTIONS_READ_ONLY=1` support. Verify that
manual scheduling, login, cancellation and credential changes return 403 here
while the production owner remains responsible for bank synchronization.
Only non-mutating readiness checks are permitted. A stopped candidate is not
a request to roll back user data.

## Offline checks

```sh
for stage in dev prestable; do
  helm template "monori-$stage" charts/monori -n "monori-$stage" \
    -f "deploy/monori/stages/$stage.yaml" >/dev/null
done
python -m pytest -q tests/fast/test_monori_stages.py
```

### Shared schema request

After Dev acceptance and compatibility review, the release `migrate` job writes
`charts/monori/files/release-schema.json` on main. Do not populate this file by
hand. Only the matching production predecessor consumes it. The ServiceAccount
annotation starts auto-sync without replacing serving Pods; Argo runs the
transactional PreSync Job with the candidate backend digest. The normal release
promotion removes the file. The four fields are `base`, `candidate`, `digest`
and `run`; unknown protocols fail rendering rather than falling back to the
embedded executor. A matching request has no Kubernetes retries. This does not
prevent another Argo operation. On timeout, SIGTERM or a lost commit response,
inspect the exact Git revision, operation result, hook phase and image, then
obtain a read-only schema and catalog check before authorizing a repeat.
A missing hook is not proof of failure. Never restore an old request when
reverting a promotion: matching the old base would reactivate it. A rollback to
an older image without a compatible migrator can fail PreSync; stop and review
rather than changing the version marker. On cancellation after push, inspect Argo and the
schema revision before any new rollout. An applied migration is not undone by
canceling Actions or reverting Git. Keep the candidate migrator pinned while
serving the compatible predecessor; never force a downgrade.

Prestable OIDC egress follows normal DNS. Verified discovery and JWKS over TLS
from a disposable tokenless Pod in `monori-prestable` with only DNS and HOME
`109.173.40.247/32:443` allowed. Recheck before changing public ingress IPs;
never add a workload hosts override or permit arbitrary HTTPS egress.

`monori-prestable/monori-postgres` contains only `MONORI_DATABASE_URL` with
`sslmode=verify-full` and `/pg-ca/ca.crt`. The dedicated `monori_prestable`
login has a limit of eight connections and no role memberships, database or
schema creation, migration, console or sync ownership rights. Only the API
can connect to the common primary on TCP 5432. The runtime verifies its login,
database and privilege boundaries. New tables require explicit privilege review;
never grant `monori_writer` membership or copy Production's URL.

### Prestable OIDC finish: permission denied for table users

The `71808c1c` login handler writes the login timestamp and recomputes admin
status in one statement. Never grant the stage an admin update on `public.users`.
The one-time [compatibility projection](prestable-login.sql) is for the `monori`
database only. Apply with `psql -X -v ON_ERROR_STOP=1` after checking the
primary, role boundaries and default `"$user", public` search path. The schema
is owned by `monori_owner`, not the stage login. Only the stage resolves the
view by default. Its invoker trigger discards the admin assignment and updates
only `last_login`; login events remain in the original transaction. No production
table trigger or production role setting is involved.

After all stage instances write only the timestamp, retire the view, then
`monori_prestable.login_stamp()` and the empty schema in one transaction without
CASCADE, retaining only the column grant. Do so before changing the users table
shape. To roll back the bridge completely, also revoke `UPDATE (last_login)` on
`public.users` from `monori_prestable`; older stage login will fail closed.
