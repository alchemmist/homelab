# Which quality gates actually run in CI

`qg.yaml` schedules 32 blocking quality nodes. `make manifests` is **not** one of
them, and a few others are commented out alongside it:

```yaml
# Temporarily unscheduled (PR #580): tests-fast, manifests.
# Their Make targets remain available for local diagnosis and restoration.
```

The comment sits above the `nodes:` mapping, so it covers exactly the nodes that
would have followed it; `tests-medium` is scheduled and does run. The practical
consequence for anyone reading a `manifests` finding count in a PR description or
commit message is stated below, because it is easy to get wrong.

## A green PR does not validate a manifests finding count

`gh pr checks` reporting 32/32 pass says nothing about `make manifests`, because
that gate is not in the set. When a branch claims "777 blocking findings became
776", the only evidence for that number is a local `make manifests` run. So
every count claim on this work must carry its own measurement, and specifically:

- the pinned toolchain, i.e. `.quality-tools/bin` on `PATH` with kube-linter
  0.8.3 and the `make`-installed `uv` environment, since the count is
  tool-version sensitive;
- the same commit that the claim is made about, so the number is not a mixture of
  base and head state.

The gate also exits non-zero at the current level, which is intended open debt:
`ci/quality/common.py` keeps 409 historical entries as non-blocking while 776
findings remain blocking. A future change that drops the count does not make the
target pass, and a change that raises it does not fail CI - so `make manifests`
has to be run by hand and compared finding-by-finding, not inferred from CI.

## Why this is written down now

While working the `job-ttl-seconds-after-finished` class it became tempting to
treat "CI is green" as corroboration that a rendered-chart edit changed the right
finding. It is not corroboration at all: `quality-manifests` exists as a profile
in `qg.yaml` (it installs `kubeconform` and `kube-linter`) but no scheduled node
uses it, so the rendered-object gate is dormant in CI. The local gate is the
authority, and the restoration of the scheduled node is a separate owner decision
from any single chart fix, since re-enabling it would fail every PR at the current
776 findings.

Restoring the node means scheduling `quality-manifests` again with `make manifests`
and either burning down the remaining findings or accepting a permanently red
quality graph; neither is a change to make as a side effect of a chart fix.
