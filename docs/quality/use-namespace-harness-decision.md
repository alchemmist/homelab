# The `use-namespace` harness change is an open owner decision, not pending work

## Why this note exists

Fifteen `kube-linter-use-namespace` findings come from one place: `default_targets()`
in `ci/quality/charts.py` renders every chart root that no Argo CD Application consumes
with `"namespace": "default"`, and the rule is kube-linter's `defaultnamespace` check,
which fires on that **literal string** rather than on a missing field. Rewriting only
that render input measures 777 → 762 (or 780 → 765 at the earlier review point) with the
same 72 targets and no new rule, no render failure and no schema failure.

That number is easy to chase and was chased, in PR #874, by setting
`namespace: quality-placeholder`. This note records why that change must **not** be
merged as-is, so the same fix is not re-attempted from the number alone.

## Main already considered and declined it

`docs/quality/use-namespace-residuals.md` on `main` measures the rewrite and then states
it is "deliberately not made here", for a reason that is not about the finding count:

> `docs/quality/checkpoints/parent-autonomy-source-boundary-review.md` requires that the
> unconsumed-root target set "must not be hidden or omitted"; retargeting the namespace
> those roots render into is close to that boundary, and it improves a number rather
> than a chart, so it needs an owner decision rather than an automated commit.

I re-checked that this is current rather than stale, because a declined note is easily
outlived by the code: `ci/quality/charts.py` on `origin/main` still hardcodes
`"namespace": "default"`, and `quality-placeholder` appears nowhere in `ci/` or `docs/`
on `main`. The decision still stands, so the 15 findings are still open debt with a
named owner input — not an oversight.

The governing sentence, from the autonomy review:

> CI charts.targets includes every unconsumed chart root; this root must not be hidden
> or omitted.

## What that boundary actually rules out

Reading the two together, the constraint protects the **target set and its meaning**,
and the placeholder sits right on the line for a reason worth stating precisely:

- It does **not** remove a target, and it does not suppress or accept a finding. All 72
  targets keep rendering and `defaultnamespace` stays in the policy.
- It **does** change what the namespace input means. Today the render input is the
  literal string a real cluster would use for anything installed without an explicit
  namespace, which is why a chart that omits `metadata.namespace` is rightly flagged:
  it would land in `default`. A placeholder asserts "this value is a render input, not a
  placement claim", and if that assertion is not the owner's position then the check has
  been quietly redefined while the count improved.

So this is not a safe-by-construction change that merely needs a rebase. It is the
second of the two outcomes main lists, chosen by writing a value instead of by being
given one.

## The two owner inputs that do settle it

Both are main's options, restated with what each costs:

1. **Declare the render namespace a placeholder**, on the basis that the value is an
   input and not a placement claim. One line in `ci/quality/charts.py`, closes 15
   findings, and is only correct if the owner accepts that unconsumed roots are not
   being claimed to land in `default`.
2. **Keep the render context and stop treating these as open debt**, since no chart is
   wrong. Zero code change, closes nothing in the report, and requires the 15 rows to be
   dispositioned as expected rather than counted as pending work.

## The two that stay blocking either way

Neither option touches these, and PR #874 does not fix them:

- **`charts/authwall` (2)** — genuinely unpinned; the chart emits no
  `metadata.namespace` and has no Application here, so the harness input is its only
  gate. Needs the real destination namespace, or an Application to read one from. This
  is the case where the harness artifact and a real chart defect overlap.
- **`charts/litellm` (1)** — addable only through the in-tree fork patch
  `deploy/platform/litellm/fork/helm-tests-and-namespace.patch`, which moves a reversed
  digest and the `27b15dba…` render pin in
  `services/public_entry/litellm_fixture.py` with it, and edits the pod spec of a
  production LLM proxy for a lint-only gain. Left for an owner call.

## Verification

No code change is proposed here. Numbers re-checked on `origin/main` @ `0d7be6444` with
the pinned toolchain (kube-linter 0.8.3, kubeconform 0.8.0, Helm 4.3.2): 72 targets, 777
blocking findings; `ci/quality/charts.py` line 196 still `"namespace": "default"`;
`git grep quality-placeholder origin/main -- ci docs` empty.
