# Monori release-stage activation

These Argo Application definitions are deliberately outside the recursive
`deploy/argocd/apps` root. They neither provision credentials nor register live
hosts. Use the reviewed GitOps onboarding path only after the prerequisites
below are verified. The chart renders three workloads with the same immutable
pins. Each stage has its own namespace, ingress, TLS, service account, claims,
application keys and secret references. The initial pins are a rendering
baseline, not proof of a release. Update all three from one verified manifest.

## Dev

Provision `monori-dev` and dedicated retained `monori-dev-back` and
`monori-dev-sync` claims with fresh application keys. Set up a dedicated
`monori_dev` database on pg-internal with synthetic data, the existing owner,
migrator, application and console privilege model, verified TLS and an explicit
inbound policy for the Dev API and schema job only. Verify the roles cannot
connect to any real ledger. Do not copy production credentials. Bootstrap a
supported schema and synthetic reviewer ledger once; never replay bootstrap
on rollout. The chart's schema hook upgrades an existing DB, refuses a different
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
shared-write approval, restore rehearsal, two-version compatibility, isolated
SSO and an audited single sync owner are complete. Provision the dedicated
`socrat-monori-prestable` OIDC client, callback and separate secret. Validate
existing admission policy and account links; never use password fallback.
Use dedicated claims. The chart never runs a Prestable schema job. It requires
the target revision to be present already. Do not copy the production sync
volume, start a duplicate worker against live state or run Playwright here.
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
