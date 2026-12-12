# pgAdmin: database access on Socrat

Use [the existing pgAdmin](https://pg.socrat.alchemmist.xyz/) for all three clusters.
For a request such as “read Wishlist”, **do not grant `pgadmin-reader`**. That is
shared access across clusters. Start with the requested cluster, database and
operations, then check whether the scoped connection is actually enabled.

| Task | Start here |
| --- | --- |
| Sign in, find a database or request access | [Public user guide](https://wiki.socrat.alchemmist.xyz/platform/pgadmin/) |
| Add or remove a person on the existing Wishlist connection | [Membership and revocation](#membership-and-revocation) |
| Prepare roles for a project or enable a new connection | [Database access catalog](pgadmin-catalog.md) |
| Diagnose a denial, missing server or missing table | [Troubleshooting](#troubleshooting) |
| Check the topology, failover or CA rotation | [PostgreSQL reference](postgresql.md) and [operations](postgres-platform.md) |

## Active access paths

The December 12, 2026 rollout uses **one** `postgres/pgadmin` Deployment and one
Authentik application, `pgadmin`. The groups in Object Explorer are folders,
not extra PostgreSQL clusters. Six shared server definitions represent three
physical clusters in two views. A user should see the view for their assignment.

| Authentik admission group | pgAdmin server group | Connection and effective scope |
| --- | --- | --- |
| `homelab-owner` or `pgadmin-reader` | `Socrat` | `pgadmin_browser` on each cluster, maintenance DB `postgres`. Broad read access via explicit SQL grants; not automatically every new object. |
| `pgadmin-reader-wishlist` | `Socrat (restricted)` | Only `pg-common` has managed credentials. `pgadmin_wishlist_reader` connects to `wishlist` and inherits `wishlist_reader`. |
| Other catalog reader and writer groups | None by default | Reserved identities only. No login, application binding, server mapping or password delivery is implied. |
| `pgadmin-admin` or `pgadmin-writer` alone | None | Neither enables UI administration or write access. The old `pgadmin_writer` SQL role is not used by shared servers. |

```text
Socrat (restricted)
├── pg-common
│   └── Databases
│       ├── wishlist       readable
│       └── other names    catalog visibility only
├── pg-critical            no managed credentials
└── pg-internal            no managed credentials
```

A list of 19 databases is not 19 grants. The database catalog is visible inside
`pg-common`. PostgreSQL rejects other database connections for the scoped login.
The two other server registrations have no `PasswordExecCommand`; they show the
topology, not an entitlement to browse those clusters. Do not enter the user's
SSO password or an application credential into a database prompt.

## What authorizes each step

1. **Web sign-in.** Traefik routes `pg.socrat.alchemmist.xyz` to pgAdmin. Native
   OAuth2 auto-login uses Authentik provider `homelab-pgadmin`, client
   `socrat-pgadmin`, a strict `/oauth2/authorize` callback and scopes
   `openid email profile groups`. Authentik checks application bindings. The
   bootstrap account has no local web login. The [OIDC registration tool](../../../scripts/provision-pgadmin-oidc.py)
   validates existing optional bindings; it does not grant memberships.
2. **Server visibility.** The [Helm template](../../../charts/postgres-platform/templates/pgadmin.yaml)
   checks `OAUTH2_ADDITIONAL_CLAIMS`, takes `email` as the username and maps
   `groups` via `OAUTH2_SERVER_GROUP_CLAIM_MAPPING`. This is evaluated at login.
   A stale session can show an old tree. Visibility alone is not SQL isolation.
3. **Credential selection.** The `cluster-browser` helper checks OAuth2 source,
   exact CNPG service hostname, port 5432, authenticated pgAdmin username,
   requested SQL login and **maintenance** database. It reads private, disjoint
   email lists. Missing entries get no password; an email in both lists is
   denied on both paths. Neither a wildcard group name nor a manually added
   server should produce a different credential. Password saving is disabled.
4. **Connection isolation.** The client uses `sslmode=verify-full` against
   `pg-<tier>-rw.postgres.svc.cluster.local`. The `-rw` endpoint follows the
   primary; it does not confer write privileges. The [CNPG cluster template](../../../charts/postgres-platform/templates/clusters.yaml)
   places a TLS-only SCRAM rule for `wishlist` before a catch-all rejection
   for `pgadmin_wishlist_reader`, both before generic rules. This matters even
   where `PUBLIC` has `CONNECT`. Check every replica before failover.
5. **Object permissions.** `CONNECT`, schema `USAGE`, table grants and row-level
   security determine actual access. SQL logs identify the shared database
   login, not the SSO user. Correlate with identity and pgAdmin logs for a
   time-bounded audit; do not claim per-person SQL attribution.

## Membership and revocation

Use this procedure only for an already activated mapping. A catalog entry alone
requires [activation](pgadmin-catalog.md#activate-a-new-connection) first.

1. Record approval, intended operations and expiry. Verify the active Authentik
   account against its reviewed UUID, unique email and current pgAdmin username.
   Confirm control of the email and review inherited groups. Stop on a mismatch,
   an unverified change, a duplicate or conflicting broad access. Do not remove
   existing privileges as a side effect of onboarding.
2. Back up the current group, application bindings and relevant Secret privately.
   Check that `pgadmin-reader-wishlist` has no admin rights, parents, children
   or unrelated bindings. Preserve all other members and the existing owner.
3. Update only the intended list in the `postgres/pgadmin-reader-access` Secret:
   `wishlist-users` for scoped access, `global-users` for separately approved
   broad access. Use one exact pgAdmin email per line; preserve both keys.
   Verify the projected file has refreshed without printing its contents.
   The lists are **not** populated by the Authentik blueprint.
4. Add the user only to `pgadmin-reader-wishlist` in Authentik. Have them sign
   out of pgAdmin and start a fresh personal SSO session with MFA. Confirm the
   restricted view, successful read, and negative tests below. Do not sign in
   as another user. Record the checks separately from the membership change.
5. For revocation, remove the allowlist entry and group membership, verify the
   projection, then invalidate relevant active sessions under approval. Membership
   changes do not close existing PostgreSQL connections. Avoid killing an entire
   shared login's sessions when revoking one user. Recheck with fresh SSO.
   Treat an email change as revocation of the old address plus reviewed enrollment.

## Verification

Use the intended account in Query Tool on `pg-common → Databases → wishlist`.
The following reads metadata only. For the restricted connection expect
`wishlist`, `pgadmin_wishlist_reader`, schema usage and no table writes.
Counts can change with migrations; row policies are not tested by this query.

```sql
SELECT current_database(), current_user,
       has_schema_privilege(current_user, 'public', 'USAGE') AS schema_usage;

SELECT count(*) AS tables,
       count(*) FILTER (WHERE has_table_privilege(oid, 'SELECT')) AS readable,
       count(*) FILTER (WHERE has_table_privilege(oid, 'INSERT,UPDATE,DELETE,TRUNCATE')) AS writable
FROM pg_class
WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p');
```

For operator acceptance, inspect HBA on each instance using an authorized
administrative session, not the reader. Compare the effective order with the
chart. A file listing alone is not proof of reload or a connection denial.

```sql
SELECT rule_number, type, database, user_name, auth_method, error
FROM pg_hba_file_rules
WHERE user_name && ARRAY['pgadmin_wishlist_reader', 'all'] OR error IS NOT NULL
ORDER BY rule_number;
```

Verify a live TLS connection to `wishlist` and rejection of `postgres` and `app`
with the same scoped login, not a bad password. Verify the scoped identity cannot
obtain the broad credential for any tier. Test DML only on an approved disposable
fixture, never by changing production rows. Check a nonmember is denied and the
existing broader view still works. A redirect to Authentik proves neither.

## Troubleshooting

| Symptom | Check first |
| --- | --- |
| Authentik shows “Permission denied” before returning to pgAdmin | Confirm the selected account, active status, application binding and membership. SQL grants cannot repair an SSO denial. |
| Login succeeds but the tree is empty or still says `Wishlist` | Start fresh SSO. Check the `groups` claim, exact mapped group names, active ConfigMap and imported server definitions. |
| Database password prompt on the permitted connection | Confirm email spelling and list projection, no overlap, `pg-common`, maintenance DB `wishlist`, scoped username and helper assignment. Do not supply an admin password. |
| Red crosses, an HBA rejection or `permission denied for database` | For other databases this is expected. For the intended database check destination, TLS, HBA order, login state and `CONNECT`. HBA rejection and missing SQL privileges are distinct. |
| Server opens but a table fails | Check schema `USAGE`, table owner, grants, new migration owner, default privileges and RLS. Do not grant global read to fix one table. |
| Missing `root.crt` or certificate error | Check the trust bundle and service DNS. Non-owner SharedServer rows can omit the owner's CA filename. Never disable verification. |
| Group exists but no connection works | Check the [catalog stages](pgadmin-catalog.md). Creating the group is not activation. |

## Deployment and rollback

The [Argo CD Application](../../../deploy/argocd/apps/postgres-platform.yaml)
uses `main` and the existing `pgadmin-state` PVC. Preserve that volume and take a
private settings backup before changing shared server definitions. They are
reimported at startup. The single replica uses `Recreate`; a short interruption
is possible. Check rollout, readiness, server import and HTTPS, not just sync.

Keep `pgadmin-bootstrap`, `pgadmin-oidc`, `pgadmin-browser-{common,critical,internal}`,
`pgadmin-wishlist-reader` and the access lists outside Git. Each cluster has a
separate password. Rotate SQL credentials through CNPG. After CA rotation roll
pgAdmin to rebuild libpq's default `root.crt` from the three public CNPG CAs;
verify `verify-full` without explicitly supplying `sslrootcert`.

DNS remains HOME-only. `pgadmin-public-dns.yml` checks four authoritative writers;
the VPS ingress does not watch `postgres`. Do not widen its Secret access or use
a hosts override as evidence of public readiness.

**Rollback order matters.** Remove scoped admission, verify membership changes
and close scoped sessions before disabling `wishlistReaderLogin`. That flag also
selects the old v4 helper, which lacks per-user checks. Keep `wishlistReader`
enabled so HBA stays enforced. Verify NOLOGIN on the current primary and do not
prune the PVC, remove a live HBA rule or change global reader grants.

## Historical verification as of 22 November 2026

**At that time:** Authentik admits `homelab-owner`; all three shared connections use `pgadmin_browser`. PostgreSQL sees that shared role, not the SSO username. SQL privileges determine data access, not the user's pgAdmin administrator status.

| Cluster | Databases verified from the pgAdmin pod |
|---|---:|
| `pg-common` | 18 |
| `pg-critical` | 7 |
| `pg-internal` | 1 |

At verification time, `pgadmin_browser` could connect to all 26 non-template databases that allowed connections. It had `CONNECT` on those databases, `USAGE` on application schemas and `SELECT` on existing tables, views and sequences. These are explicit SQL grants, not `pg_read_all_data`. New databases and objects do not automatically inherit them. Row-level security was not disabled.

**Prepared but not enabled at that time:** Authentik has `pgadmin-reader`, `pgadmin-writer` and `pgadmin-admin` groups. Membership of `alchemmist` in `pgadmin-writer` was verified. That membership alone does not yet grant sign-in without `homelab-owner`, or write access. Each cluster has a separate `pgadmin_writer` SQL role (`NOLOGIN`) with read access, `INSERT`/`UPDATE`/`DELETE` on existing application tables and permission to use sequences. It has no `TRUNCATE`, DDL, `SUPERUSER` or `BYPASSRLS` privileges. The pgAdmin connections do not use this role yet.

**Historical acceptance criteria:** in a browser, verify that a writer can perform DML on a test table and roll back the transaction. A reader must be denied, including when attempting to use the writer connection directly. Separately verify admission for a UI administrator and denial for a user without the groups. Do not expand the privileges of the shared `pgadmin_browser` role. Write access across databases includes Authentik data: once enabled, `pgadmin-writer` membership will be highly privileged.

**Troubleshooting:** if the server expands but one database returns `permission denied for database`, check `CONNECT` on that database. If libpq reports a missing `root.crt`, check the file in the running pod; do not disable TLS verification. After the CA fix, a temporary Chrome user completed OAuth2 and TOTP and expanded all three servers. The test account and profile were removed. This verified connectivity, not write access.
