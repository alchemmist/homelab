# litellm-branding: bound the require-existing-branding init container

## What was wrong

`litellm-branding` runs a `require-existing-branding` init container
(`charts/litellm-infra/templates/branding.yaml`) that checks three branding
asset files exist before the nginx container starts. It had **no CPU or memory
requests or limits**, so kube-linter reported `unset-cpu-requirements` and
`unset-memory-requirements` for the release, and the container could consume an
unbounded amount of the node during the (trivial) file check.

## Fix

Bound the init container with the same budget already used by the long-running
`nginx` container in the same Pod (`10m/16Mi → 100m/64Mi`). The init container
only `test -s` three small files, so this is a generous ceiling for its work
and keeps the Pod's total request and ceiling unchanged relative to the
already-reviewed nginx bound.

## Metric impact

Closes two kube-linter findings for `litellm-branding`:

- `unset-cpu-requirements`
- `unset-memory-requirements`

Net: **−2** blocking findings.

`non-isolated-pod` for `litellm-branding` remains: the Pod intentionally has no
NetworkPolicy because the branding assets are served over the shared public-web
ingress path, and isolating it would break the ingress. That is an accepted
trade-off, tracked separately, not addressed here.
