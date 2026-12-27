# pgAdmin database access catalog

[Using pgAdmin and granting an existing connection](pgadmin.md) is a different
operation from preparing a project. This page describes what Argo CD creates,
what an operator must apply after migrations and what remains disabled.

## Three independent stages

| Stage | Trigger | Result | Not included |
| --- | --- | --- | --- |
| Register a database | Merge the reviewed catalog change | Two CNPG `NOLOGIN` roles and two Authentik groups | Database creation, table privileges, users, passwords or admission |
| Prepare SQL privileges | Operator runs the guarded SQL on a reviewed primary after migrations | Schema, object and default grants to unused roles | Permission for a person to log in |
| Activate a connection | Separate change and acceptance tests | Scoped SQL login, HBA, pgAdmin mapping, credential policy and SSO binding | Automatic admission for future databases or people |

A database created manually or by another chart does **not** enter this inventory
by discovery. The automatic part starts when its name is added to the shared
[database-access.yaml](../../../deploy/platform/postgres-platform/database-access.yaml).
The registry is a desired list, not a live SQL or permission audit.

## Names and ownership

| Target | Authentik group | PostgreSQL role in that cluster |
| --- | --- | --- |
| `pg-common/wishlist`, read | `pgadmin-reader-wishlist` | `wishlist_reader` |
| `pg-common/wishlist`, write | `pgadmin-writer-wishlist` | `wishlist_writer` |
| `pg-common/open_webui`, read | `pgadmin-reader-open_webui` | `open_webui_reader` |
| `pg-critical/postgres`, write | `pgadmin-writer-pg-critical-postgres` | `postgres_writer` (reserved) |

Names preserve underscores. PostgreSQL roles are cluster-wide, not per database;
identical SQL names in different clusters refer to different roles. IdP groups
are global, so `app` and `postgres` always include the cluster. Other duplicate
database names are rejected by the Authentik chart. Resolve a collision before
merging: the two Applications reconcile independently, not atomically.

- [PostgreSQL Application](../../../deploy/argocd/apps/postgres-platform.yaml) →
  [role generator](../../../charts/postgres-platform/templates/_database_access.tpl) →
  [common and critical](../../../charts/postgres-platform/templates/clusters.yaml)
  and [internal](../../../charts/postgres-platform/templates/internal.yaml).
  `wishlist_reader` is emitted separately when `wishlistReader` is enabled;
  the generator deliberately avoids a duplicate. CNPG manages the role identity,
  not object ACLs. The login `pgadmin_wishlist_reader` is a different role.
- [Authentik Application](../../../deploy/argocd/apps/authentik.yaml) →
  [blueprint ConfigMap](../../../charts/authentik/templates/pgadmin-groups.yaml) →
  [worker mount](../../../deploy/platform/authentik/values.yaml). The worker
  discovers the blueprint asynchronously. `state: created` skips existing
  identities; it neither reconciles group membership nor fixes privileged drift.
  A successful import does not certify existing groups are safe.

## Add a project

1. Record cluster, exact database name, owner, schemas, migration roles, access
   purpose and approver. Provision the database and application credentials using
   the project's normal process. Do not use the human browser account for an app.
2. Before registering, check both generated role names on the target cluster and
   both group names in Authentik. Stop on unexpected existing identities, members,
   owners or privileges. Names must match `^[a-z][a-z0-9_]{0,55}$`; `pg_*`,
   `pgadmin`, `pgadmin_wishlist`, `template0` and `template1` are disallowed.
3. Append the name once under its cluster in the catalog. For example, adding
   `catalog_demo` under `pg-internal` produces `catalog_demo_reader` and
   `catalog_demo_writer` there, plus `pgadmin-reader-catalog_demo` and
   `pgadmin-writer-catalog_demo` in Authentik. Do not replace the rest of the list.
4. Render both releases with the actual Application inputs. Compare before and
   after: expect only the intended managed roles and blueprint entries. Verify
   existing logins, HBA, server mappings, Service and Ingress remain unchanged.
   After this review, update **only** the changed catalog line in
   [the Authentik fixture pins](../../../services/public_entry/authentik_fixture.sha256).
   Do not refresh unrelated pins or suppress a drift failure.

```sh
catalog=deploy/platform/postgres-platform/database-access.yaml
helm lint charts/postgres-platform -f "$catalog" \
  --set enabled=true,wishlistReader=true,wishlistReaderLogin=true
helm lint charts/authentik -f "$catalog" -f deploy/platform/authentik/values.yaml
shasum -a 256 "$catalog"
shasum -a 256 -c services/public_entry/authentik_fixture.sha256
uv run --locked pytest -q tests/medium/test_pgadmin_catalog.py \
  tests/medium/test_pgadmin_wishlist.py tests/medium/test_postgres_platform_render.py
make ingress-parity
```

5. After GitOps reconciliation, check the exact revision and flags in both
   Applications. Confirm CNPG lists the roles as reconciled and check SQL on the
   current primary. In Authentik verify `Socrat pgAdmin database groups` is
   enabled and successful, both groups exist exactly once, are unprivileged,
   empty and unbound. Never re-create an existing group to repair a delay.

```sh
kubectl --context Socrat -n postgres get clusters.postgresql.cnpg.io
kubectl --context Socrat -n identity rollout status deployment/authentik-worker
```

```sql
SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
       rolreplication, rolbypassrls
FROM pg_roles
WHERE rolname IN (current_database() || '_reader', current_database() || '_writer');

SELECT pg_get_userbyid(roleid) AS granted_role, pg_get_userbyid(member) AS recipient
FROM pg_auth_members
WHERE roleid IN (SELECT oid FROM pg_roles WHERE rolname IN
    (current_database() || '_reader', current_database() || '_writer'))
   OR member IN (SELECT oid FROM pg_roles WHERE rolname IN
    (current_database() || '_reader', current_database() || '_writer'));
```

For a new project expect two rows of false flags and no memberships. An activated
login is not a new project. Never grant a group to an owner, global browser or
another role just to test it.

## Prepare privileges after migrations

Review [pgadmin-prepare-access.sql](../../../scripts/pgadmin-prepare-access.sql)
before use. Confirm the target database, current primary, role ownership, ACLs,
PUBLIC privileges, RLS, functions, views and migration owners. Save a private
snapshot of database, schema, object and default ACLs plus memberships. Use an
approved connection profile; never put passwords in arguments or Git.

```sh
# Example only: use a verified project-specific connection, not a default host.
psql -X -v ON_ERROR_STOP=1 -d 'service=reviewed-project-primary dbname=catalog_demo' \
  -f scripts/pgadmin-prepare-access.sql
```

The script uses a transaction per database with lock and statement timeouts.
It refuses maintenance databases, standby execution, superuser owners and
privileged, login-capable or associated target roles. It skips `wishlist_reader`
because that group already serves a live login. It grants no membership.

| Permission added | Reader | Writer |
| --- | --- | --- |
| Database `CONNECT`, schema `USAGE` | Yes | Yes |
| Existing owner tables and partitioned tables | `SELECT` | `SELECT`, `INSERT`, `UPDATE`, `DELETE` |
| Existing owner views and materialized views | `SELECT` | `SELECT` |
| Owner sequences | None | `USAGE` |
| Schema creation, `TRUNCATE`, role administration, RLS bypass | None | None |

The script selects non-system schemas containing supported objects owned by the
**database owner** and excludes extension members from existing grants. It does
not cover an empty schema, foreign tables, a new schema or a different migration
owner. Default privileges apply to future objects created by that owner in the
selected schemas. PostgreSQL's `ON TABLES` defaults also apply to new views;
review updatable views separately. A new database or an empty project needs a
post-migration check even if the script reported success. Grants are additive:
these are not guarantees about inherited privileges, PUBLIC or executable functions.

The active Wishlist reader used [its own staged grant](../../../scripts/pgadmin-wishlist-grants.sql)
on `public`. That script requires the browser login to be `NOLOGIN`; do not rerun
it on the enabled connection. For any live role, review a narrowly scoped ACL
change rather than temporarily removing members to satisfy the preparation guard.

## Activate a new connection

Only the Wishlist reader has this complete scoped path. Treat a new reader or
writer as an explicit change to the integration, not as a group assignment.

1. Use a distinct CNPG login and private credential for that database and mode.
   Stage `NOLOGIN` with membership only in the intended SQL role. Configure a
   database-specific TLS allow rule followed immediately by rejection for that
   login everywhere else. Verify order and reload on all replicas first.
2. Review the [server definitions and helper](../../../charts/postgres-platform/templates/pgadmin.yaml).
   Add only the intended credential mount, host, port, maintenance DB and login.
   Map the exact group claim to an appropriate server view, protect the helper
   separately and version the mounted configuration. Never reuse the broad
   password or the existing Wishlist allowlist for a different scope.
3. Extend the [binding validator](../../../scripts/provision-pgadmin-oidc.py)
   for the exact group. Review effective SQL privileges and back up pgAdmin state.
   Enable the login only after the restrictive rules are effective. Check TLS,
   allowed reads, rejection of other databases and denial of the wrong credential.
   For a writer, test DML in a disposable fixture with rollback; verify a reader
   cannot use the writer connection. A writer on identity data is highly privileged.
4. Bind the empty group to the existing app. Follow [membership and revocation](pgadmin.md#membership-and-revocation).
   Confirm fresh SSO, nonmember denial and existing reader continuity. For a failed
   rollout withdraw membership and admission, invalidate sessions, disable login
   while retaining HBA, then restore the reviewed configuration and ACLs. Removing
   a name from Git alone is not revocation or cleanup.

## Verified baseline: 12 December 2026

| Cluster | Catalog databases | Application databases | Reserved | SQL role pairs |
| --- | ---: | ---: | --- | ---: |
| `pg-common` | 19 | 17 | `app`, `postgres` | 19 |
| `pg-critical` | 7 | 5 | `app`, `postgres` | 7 |
| `pg-internal` | 2 | 1 | `postgres` | 2 |

The rollout verified 56 SQL group roles and 56 Authentik groups. Only the scoped
Wishlist reader group had a member. No extra grants were applied to the five
reserved database entries. Effective privilege checks covered 802 owner tables
across 23 application databases: reader SELECT on 802, reader DML on zero,
writer SELECT and row DML on 802, writer TRUNCATE on zero. This was an ACL
inspection, not 802 production writes, an RLS audit or proof of browser admission.
The scoped connection read all seven Wishlist tables with `LIMIT 0`; `postgres`
and `app` connections were rejected by HBA. Recheck after changes.
