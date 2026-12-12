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

## Isolated Wishlist reader (opt-in, not deployed by default)

Use a separate origin `pg-wishlist.socrat.alchemmist.xyz`, OAuth client, PVC and
single-login pgAdmin instance. Never grant the global reader group for this request.
The helper sees the **maintenance** database, not every connection target. CNPG HBA,
not the UI or a database filter, enforces the database boundary. PostgreSQL catalog
names may remain visible. No broad PUBLIC privilege changes are required.

1. Check that the active Authentik identity `antropophag` has no global pgAdmin
   admission or conflicting grants. Review the existing Argo diff first. Back up
   identity and database permissions. Create the unprivileged, unnested group
   `pgadmin-wishlist-reader` with this single direct member. Never reuse this group
   or SQL login for another person. Provision only the HOME DNS entry following
   the public DNS approval procedure; do not run the main pgAdmin DNS tool as-is.
2. Run `scripts/provision-pgadmin-wishlist-oidc.py` with the approved private
   `--credentials` path. Review the GET-only plan, then use `--apply` with
   `--approve-plan-hash` and a fresh `--backup-receipt`. The journal and
   `pgadmin-wishlist-oidc` Secret are independent of global pgAdmin.
3. Provision two new Secrets in `postgres` using independent generated passwords:
   `pgadmin-wishlist-bootstrap` (password) and `pgadmin-antropophag`
   (kubernetes.io/basic-auth, username `pgadmin_antropophag`, password, plus
   `email` matching the verified Authentik email used as the pgAdmin username).
   Do not expose values in Git, arguments, or output. Check both new SQL role
   names are unused before first reconciliation.
4. In the postgres-platform Application Helm values enable `wishlistReader`
   only. Verify both roles are NOLOGIN, membership is correct, and effective
   `pg_hba_file_rules` on every pg-common instance allows this role only via
   TLS to wishlist before rejecting other hosts/databases. Check for earlier
   matching rules and reload errors. Stop if anything differs.
5. Run `psql -X -d wishlist -f scripts/pgadmin-wishlist-grants.sql` on the
   verified pg-common primary with authorized grant rights. Default privileges
   apply only to future objects created by `wishlist` in `public`. Recheck
   effective rights before enabling `wishlistReaderLogin` in Git.
6. Verify public TLS, nonmember denial, fresh personal SSO/MFA and `SELECT
   current_user, current_database()` in Query Tool. Verify SELECT on an approved
   table, write denial on a disposable fixture, and actual connection rejection
   for `postgres` and other databases, including manual registrations. Check
   that the global pgAdmin is unavailable to this user. Do not impersonate them.

To revoke, remove the membership, disable `wishlistReaderLogin` while retaining
`wishlistReader` and the HBA rules, verify NOLOGIN, and separately revoke active
sessions under operator approval. Argo auto-prune is off: verify retained resources
and do not assume disabling rendering stops the deployment. Preserve the PVC.
