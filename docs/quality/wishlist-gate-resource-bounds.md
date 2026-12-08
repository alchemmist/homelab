# wishlist: bound the handoff-gate init container

## What was wrong

The `wishlist` release runs a handoff-gate init container that verifies the
existing database before the app container starts. In the deployed render
(`deploy/wishlist/values.yaml`, `postgresEnabled: true`) this is
`require-imported-wishlist` (`charts/wishlist/templates/deployment.yaml`), which
opens a single Postgres connection; the non-deployed SQLite branch runs
`require-existing-wishlist`, which stats the database file and checks its
header. Neither carried **any** CPU or memory request or limit, so kube-linter
reported `unset-cpu-requirements` and `unset-memory-requirements` for the
release. kube-linter attributes the finding to the `wishlist` workload but names
the gate container in the diagnostic — the app container already has a budget.

## Fix

Bound each branch with the number already reviewed for the identical gate class
elsewhere in the repo:

| Branch | Init container | requests | limits | source of the number |
|--------|----------------|----------|--------|----------------------|
| postgres (deployed) | require-imported-wishlist | `50m/96Mi` | `200m/256Mi` | spi-triage `require-existing-spi` (same class: one DB connection on the app image), merged in #912 |
| sqlite (not deployed) | require-existing-wishlist | `25m/64Mi` | `200m/256Mi` | open-terminal/open-webui `require-verified-migration` (same class: one file check on the app image), merged in #912 |

No number is invented or copied from an unrelated neighbour: each value is the
project's own reviewed budget for a gate that performs the same trivial work on
the same kind of image. Both template branches are bounded so the chart cannot
regress if the backend flag flips.

## Metric impact

Closes **two** blocking findings for `wishlist`:

- `unset-cpu-requirements`
- `unset-memory-requirements`

Net: **−2**. `wishlist` had no sealed owner-render digest, so no route
`DEPLOYMENT_SHA256`/render pin needed re-sealing (unlike `format-quorum`).

## Why format-quorum's identical gate is left open

`format-quorum` has the same unbounded `require-existing-format-data`
(`test -s` marker check) gate, but its owner render is sealed by a pinned
deployment digest in `services/public_entry/routes/format_quorum.py`. The seal
comment and `docs/quality/format-quorum-manifest-residuals.md` record a prior
seal that was **reverted** because the handoff-gate init container was changed
without runtime evidence ("the handoff gate, a real analysis run, and a restart
all succeed"). Adding resources to that container would break the pin and require
re-sealing without that evidence, so it is deliberately **not** done here. It is
tracked in the residuals note, not suppressed.
