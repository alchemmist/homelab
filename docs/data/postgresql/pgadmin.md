# pgAdmin

`pg.socrat.alchemmist.xyz` → Traefik → `postgres/pgadmin` (one replica, persistent settings).
Native OAuth2 only, provider `homelab-pgadmin`, strict `/oauth2/authorize` callback,
`homelab-owner` or `pgadmin-reader` binding and matching group claim. The bootstrap account has no local web login.
PostgreSQL login is separate from Authentik: use an authorized database role, not the bootstrap password.
Shared server definitions use the three CNPG `-rw` Services and per-cluster CA certificates.
Shared reader connections use `pgadmin_browser`, a non-admin CNPG-managed login per cluster.
Provision distinct Kubernetes basic-auth Secrets `pgadmin-browser-{common,critical,internal}`
(username `pgadmin_browser`, independently generated passwords) before deploying. The named
password helper accepts only OAuth2 and the exact database hosts, port and login. Keep the
Secrets outside Git. No password saving or master-password prompt. Rotate through CNPG;
never enable the postgres superuser for UI access.
The removed async standby was outside `pg-critical`'s synchronous quorum.

Desired state: `charts/postgres-platform/templates/pgadmin.yaml`. Keep `pgadmin-bootstrap`
and `pgadmin-oidc` Secrets out of Git. The DNS playbook `pgadmin-public-dns.yml` checks all
four authoritative zone writers before a serial approved record addition; don't use a client
hosts override to declare the public deployment complete. Verify public TLS, anonymous redirect,
owner sign-in, and denied access for a nonmember before acceptance.

DNS is HOME-only: the VPS ingress does not watch namespace `postgres`. Do not grant the edge controller watch access to database Secrets to publish this UI.

Non-owner SharedServer rows omit the owner's CA filename. Keep `verify-full`; the init container builds libpq's default `root.crt` from only the three public CNPG CA certificates. Roll pgAdmin when a cluster CA rotates. Verify a connection **without** supplying `sslrootcert`, using the shared login and its password helper.

Readers use the same read-only database connections as owners. Grant or revoke the personal account in the `pgadmin-reader` group, then start a fresh SSO session. No writer or UI administrator rights are conferred.

## Historical verification as of 22 November 2026

**Active:** Authentik admits `homelab-owner`; all three shared connections use `pgadmin_browser`. PostgreSQL sees that shared role, not the SSO username. SQL privileges determine data access, not the user's pgAdmin administrator status.

| Cluster | Databases verified from the pgAdmin pod |
|---|---:|
| `pg-common` | 18 |
| `pg-critical` | 7 |
| `pg-internal` | 1 |

At verification time, `pgadmin_browser` could connect to all 26 non-template databases that allowed connections. It had `CONNECT` on those databases, `USAGE` on application schemas and `SELECT` on existing tables, views and sequences. These are explicit SQL grants, not `pg_read_all_data`. New databases and objects do not automatically inherit them. Row-level security was not disabled.

**Prepared but not enabled:** Authentik has `pgadmin-reader`, `pgadmin-writer` and `pgadmin-admin` groups. Membership of `alchemmist` in `pgadmin-writer` was verified. That membership alone does not yet grant sign-in without `homelab-owner`, or write access. Each cluster has a separate `pgadmin_writer` SQL role (`NOLOGIN`) with read access, `INSERT`/`UPDATE`/`DELETE` on existing application tables and permission to use sequences. It has no `TRUNCATE`, DDL, `SUPERUSER` or `BYPASSRLS` privileges. The pgAdmin connections do not use this role yet.

**Acceptance criteria:** in a browser, verify that a writer can perform DML on a test table and roll back the transaction. A reader must be denied, including when attempting to use the writer connection directly. Separately verify admission for a UI administrator and denial for a user without the groups. Do not expand the privileges of the shared `pgadmin_browser` role. Write access across databases includes Authentik data: once enabled, `pgadmin-writer` membership will be highly privileged.

**Troubleshooting:** if the server expands but one database returns `permission denied for database`, check `CONNECT` on that database. If libpq reports a missing `root.crt`, check the file in the running pod; do not disable TLS verification. After the CA fix, a temporary Chrome user completed OAuth2 and TOTP and expanded all three servers. The test account and profile were removed. This verified connectivity, not write access.

## Scoped access in the existing pgAdmin (opt-in)

`pgadmin-reader-<database>` is a naming convention, not a wildcard grant.
Only `pgadmin-reader-wishlist` is mapped, to group `Socrat (restricted)` on the existing
`pg.socrat.alchemmist.xyz` application. `homelab-owner` and `pgadmin-reader`
map to `Socrat`. Each tree uses the same three cluster names. In the restricted
view only `pg-common` has a password helper and uses `wishlist` as its maintenance
database. The other two registrations have no credentials and cannot list databases.
Other names in the `pg-common` catalog do not grant CONNECT. Refresh SSO after a
server group mapping change. Server visibility is not an SQL privilege boundary. pgAdmin
passes its authenticated username and maintenance database to the password
helper. The helper also checks independent email allowlists; PostgreSQL HBA
must deny connections to every other database even when PUBLIC has CONNECT.

1. Review the current Argo diff, take permission and identity backups, verify
   both new SQL role names are free and verify the active account `antropophag`
   has a unique, verified email and no global admission. Confirm email changes
   cannot impersonate another reader. Create `pgadmin-reader-wishlist` as an
   empty, unprivileged Authentik group with no parents, children or roles.
   Do not bind it or add members until all controls below are live.
2. In `postgres` provision `pgadmin-wishlist-reader` (basic-auth username
   `pgadmin_wishlist_reader`, independent generated password) and the private
   Secret `pgadmin-reader-access`. Its `global-users` key lists all verified
   existing global readers and owners, and `wishlist-users` lists the verified
   scoped email, one pgAdmin email per line. Keep lists disjoint. Never put
   identities or passwords in Git. These lists require operator updates when
   memberships change. SQL auditing sees the database-specific login.
3. Enable `wishlistReader` alone in postgres-platform Helm values via Git.
   Verify both roles are NOLOGIN, membership is correct, and effective HBA
   rules on every pg-common instance allow only TLS to wishlist for this login
   before rejecting all other connections. Check reload and earlier rules.
4. Run `psql -X -d wishlist -f scripts/pgadmin-wishlist-grants.sql` on the
   verified primary with grant rights. Default privileges cover only future
   tables created by `wishlist` in `public`. Verify the grants and back up
   pgAdmin state before enabling `wishlistReaderLogin` through Git.
5. Verify the v6 configuration, shared server import and existing global
   access after fresh SSO. Confirm the scoped helper denies all global logins
   and actual PostgreSQL connections to other databases fail. Then bind the
   empty group to the existing `pgadmin` application and add `antropophag`.
   Verify fresh personal SSO, SELECT, denied writes on a disposable fixture,
   and denial for nonmembers. Do not impersonate users.
6. To revoke, remove the scoped allowlist entry and membership, check projected
   Secret updates and separately invalidate active sessions. Before reverting
   to v4 remove the scoped admission binding and invalidate scoped sessions:
   v4 has no per-user helper check. Preserve HBA while the login exists.

## Database access catalog

`deploy/platform/postgres-platform/database-access.yaml` is the shared GitOps
input to the PostgreSQL and Authentik Applications. Add a new project database
under its cluster in the same change that provisions it. Compare the Authentik
render, confirm the web routes did not change, then refresh the catalog checksum
in `services/public_entry/authentik_fixture.sha256`. Argo renders two CNPG
NOLOGIN roles (`<db>_reader`, `<db>_writer`) and two create-only Authentik groups
(`pgadmin-reader-<db>`, `pgadmin-writer-<db>`). Database names are preserved,
including underscores. Shared `app` and `postgres` names use the cluster prefix
in Authentik, for example `pgadmin-reader-pg-critical-postgres`. Templates are
excluded. Other duplicate names require an explicit naming decision. Check
that names are unused in both systems before adding an entry; never adopt local
roles implicitly. Removing an entry is not revocation. Databases created outside
Git are not automatically discovered.

Group creation is not authorization. The blueprint does not add members, change
existing groups or grant admission. The existing Wishlist reader is retained.
No writer is automatically connected, especially for identity or network data.
After project migrations, snapshot the ACLs and run `scripts/pgadmin-prepare-access.sql`
with psql on the reviewed application primary and database. It requires unused
NOLOGIN roles, skips the active Wishlist reader, excludes maintenance databases,
and handles database-owner objects only. Reader gets SELECT; writer adds row DML
and sequence USAGE. No TRUNCATE, DDL, superuser or RLS bypass is granted. Default
privileges are limited to that owner in discovered schemas. Audit additional
owners, existing PUBLIC permissions, RLS, functions, views and new schemas before
activation. Keep `app` and `postgres` roles reserved without explicit grants.

For activation, separately review the database-specific login and HBA isolation,
server mapping, password helper allowlists, and SSO binding before assigning any
person. Test cross-database denial and DML permissions with a disposable fixture.
Never attach the global reader or writer to a scoped role.
