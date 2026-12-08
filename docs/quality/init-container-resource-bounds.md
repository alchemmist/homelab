# Bound long-running Deployment init containers

## What was wrong

Several repo-owned Deployments run init containers with **no CPU or memory
requests or limits**. kube-linter reports `unset-cpu-requirements` and
`unset-memory-requirements` for each unbounded init container, and an unbounded
init container can consume an unbounded share of the node before the main
container even starts.

Affected charts (all long-running Deployments/StatefulSets, not CronJobs):

- `charts/open-terminal` — `require-verified-migration`
- `charts/open-webui` — `require-verified-migration`, `prepare-tool-guard`
- `charts/spi-triage` — `retarget-bot`, `require-existing-spi`

## Fix

Bound each init container with a ceiling appropriate for the trivial work it
does (read a small JSON marker, patch one Python source file, or open one DB
connection):

| Chart | Init container | requests | limits |
|-------|----------------|----------|--------|
| open-terminal | require-verified-migration | `25m/64Mi` | `200m/256Mi` |
| open-webui | require-verified-migration | `25m/64Mi` | `200m/256Mi` |
| open-webui | prepare-tool-guard | `25m/64Mi` | `200m/256Mi` |
| spi-triage | retarget-bot | `50m/96Mi` | `200m/256Mi` |
| spi-triage | require-existing-spi | `50m/96Mi` | `200m/256Mi` |

`spi-triage` uses the `50m/96Mi` value already used by its sibling `worker`
container in the same template, so the bound is the project's own reviewed
number for this image. The `open-terminal`/`open-webui` checks open one file (or
one short-lived Postgres connection) and exit, so the `25m/64Mi` request with a
`200m/256Mi` ceiling is generous relative to actual use.

## Metric impact

Closes **five** init containers × two findings each (`unset-cpu-requirements` +
`unset-memory-requirements`) = **−10** blocking findings.

Base (main): **761** blocking findings.
Head: **751** blocking findings.

## Closed-root owners

None of these three charts is a closed-root native owner, so no route
`DEPLOYMENT_SHA256` pin needed refreshing for this change.
