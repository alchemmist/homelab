# Monori release automation

The existing n8n schedule calls the [legacy bridge](../../../charts/openhands/files/steward/release_bridge.py)
on `/clock`. It uses `repository_dispatch` with event type `monori-release`
for a full release and records acceptance in issue #853. It skips active runs
without inspecting or cancelling jobs. Only a terminal failure with the explicit
transient publication marker can request a retry via `monori-release-control`.
The incident workflow, Canvas health timer and agent publication port are gone.
The separate mutation sweep still needs the authenticated service on 8091.

## Direct clock contract

`Monori Release Clock` is the proposed replacement for the existing n8n
schedule, not a second scheduler. Every five minutes it uses native nodes
only. The graph in `clock.cjs` calls `api.github.com/repos/alchemmist/monori`
directly. It needs no bridge, issue, custom node, Code node, other workflow,
model or notification credential. This source is not proof of installation.

1. Read the last durable claim, then list `github-release.yml` runs before
   reading main. Stop for nonterminal runs, including queues and environment
   waits. Beyond one 100-run page check active statuses across the workflow.
2. Read protected main. Retry only when it still matches the latest failed
   main `workflow_dispatch` titled `Release <head_sha>`. A new main tip takes
   precedence. Read `jobs?filter=all` (at most ten 100-job pages);
   reject incomplete, duplicate or mixed-run data. Require successful
   `Admission: admitted`, `qg-verified` and `candidate`. Exactly one `publish`
   job per attempt must have failed with a failed **Transient
   registry failure** step. Every other job must be successful or skipped.
   No deployment may have started. Only attempts 1 and 2 can request
   `POST actions/jobs/<job-id>/rerun`.
   GitHub reruns that job and dependents, never the entire workflow. No
   automatic cancellation, migration, test or deployment retry.
3. Wait for any production hotfix to finish before reserving a new tip. Check
   the workflow's `head_sha` history independently of the first page. A failed,
   cancelled, skipped or successful attempt counts, including a legacy
   `repository_dispatch`. The one exception is a pre-admission failure where
   `Release <A>` was dispatched with `main_sha=A` but GitHub
   resolved `ref: main` to B. Monori must use `inputs.main_sha || github.sha`
   in the title and reject that mismatch before admission. This consumes A,
   not B. Multiple pushes during a release collapse to the newest eligible tip.
4. Recheck protected main and the Release snapshot for either action,
   atomically reserve, then send **one** POST. For a full Release through
   Dev, Prestable and production, send only the pinned SHA and patch bump to
   `actions/workflows/github-release.yml/dispatches`:
   `{"ref":"main","inputs":{"main_sha":"<40 lowercase hex>","bump":"patch"}}`.
   The workflow's protected admission and concurrency remain authoritative:
   GitHub offers no transaction between these reads and the POST.

## Credentials and controlled replacement

- Use a dedicated `httpHeaderAuth` credential **Monori Release Actions** with
  `Authorization: Bearer <token>` limited to `alchemmist/monori`, Actions
  read/write and Contents read (plus implicit Metadata read). No Issues,
  Contents write, administration, classic full-repo token or pasted secret.
- In the clock project, use one native n8n Data Table named `Monori Release Clock`.
  Create numeric columns `generation`, `last_run_number`, `run_id`, `attempt`
  and a string `sha`. Insert a single initial row (ID 1, all numbers zero).
  Do not give the workflow database credentials. Save only the table ID in
  `~/.config/n8n/monori-clock-table-id` and the GitHub credential reference
  (`{"id":"…","name":"…"}`) in `~/.config/n8n/monori-release-github.json`.
  Keep these private (directory `0700`, files `0600`).
- After approval, back up and compare the current definition/settings,
  deactivate and drain the old clock and reconcile outstanding requests.
  Confirm the new Monori admission, run title and marker are on protected
  main. `python3 scripts/n8n/release/install.py 7ABuDt86hgzrEh7d` only updates
  that existing ID. It does not create or activate workflows. Review the
  readback, failure handler and credential references before activation.
  Verify the next natural scheduled graph, not just the API definition;
  [duplicate schedulers have occurred](../../../docs/n8n/n8n-workflows.md).
  To pause or roll back, deactivate and drain first; never operate both
  clocks or replay saved executions. The mutation sweep still uses the bridge.

## Deduplication and recovery

GitHub records release history. The Data Table remembers only the last
request. Before sending a POST, the clock updates row 1 **only if** its
`generation` still matches the value read at the beginning of this tick.
On the deployed PostgreSQL-backed n8n, Update returns only changed rows;
a competing tick gets no output and stops. Do not enable Always Output Data.

The next tick must see a main `workflow_dispatch` with the requested run title
and a newer run number, or an increased attempt for the same retry run.
On a timeout or crash, no visible result means no further requests, even for
a newer main. Pause and drain the clock, then compare the row to Actions
history before intervening.
Never reset the generation or replay an uncertain POST. If GitHub definitively
rejected the request, use a deliberate manual dispatch with the same pinned
SHA if still current, or reconcile the row to the confirmed replacement run
before resuming. Keep Actions history; the row is not a permanent archive.

Offline verification: `node --test scripts/n8n/release/clock.test.cjs` exercises
workflow expressions and connections with simulated GitHub and Data Table
responses. `uv run --locked python -m pytest -q scripts/n8n/release` checks
the installer and existing integrations. Verify the Data Table race on the
installed n8n version before cutover, not against production dispatches.

## Migrations

Dev applies the candidate migrations before E2E. After acceptance the shared
ledger has one writer: the production Argo PreSync hook. Prestable never
migrates or owns background sync. An interrupted release can reuse the same
successful hook only for an identical schema tree, request and production
base. A different pending request requires operator inspection. The clock
never approves or retries a migration.
