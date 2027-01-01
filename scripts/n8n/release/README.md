# Monori release automation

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
   Only attempts 1 and 2 can request `POST actions/jobs/<job-id>/rerun`.
   GitHub reruns that job and dependents, never the entire workflow. No
   automatic cancellation, migration, test or deployment retry.
3. For a new tip check the workflow's `head_sha` history
   independently of the first page. A failed, cancelled,
   skipped or successful attempt counts. The one exception is a pre-admission
   failure where `Release <A>` was dispatched with `main_sha=A` but GitHub
   resolved `ref: main` to B. Monori must use `inputs.main_sha || github.sha`
   in the title and reject that mismatch before admission. This consumes A,
   not B. Multiple pushes during a release collapse to the newest eligible tip.
4. Recheck protected main and the Release snapshot for either action,
   atomically reserve, then send **one** POST. The release endpoint is
   `actions/workflows/github-release.yml/dispatches` with
   `{"ref":"main","inputs":{"operation":"release","bump":"patch","main_sha":"<40 lowercase hex>"}}`.
   The workflow's protected admission and concurrency remain authoritative:
   GitHub offers no transaction between these reads and the POST.

## Credentials and controlled replacement

- Use a dedicated `httpHeaderAuth` credential **Monori Release Actions** with
  `Authorization: Bearer <token>` limited to `alchemmist/monori`, Actions
  read/write and Contents read (plus implicit Metadata read). No Issues,
  Contents write, administration, classic full-repo token or pasted secret.
- On existing PostgreSQL, have the database owner provision a separate
  `monori_clock_writer` login and run [ledger.sql](ledger.sql) once as a
  different owner. Use a dedicated n8n `postgres` credential with verified
  TLS and access only to this database/schema and the granted SELECT and
  column INSERT privileges. No n8n internal-table access, schema ownership,
  CREATE, UPDATE, DELETE, inherited elevated roles or owner credential.
  Verify effective privileges including PUBLIC grants. Retain the ledger and
  back it up independently of workflow edits and execution retention.
- Store **only** the two `{"id":"…","name":"…"}` credential references in
  `~/.config/n8n/monori-release-github.json` and `monori-release-ledger.json`
  respectively (directory `0700`, files `0600`). Bind the project explicitly.
  The existing private native API key is for installation only.
- After approval, back up and compare the current definition/settings,
  deactivate and drain the old clock and reconcile outstanding requests.
  Confirm the new Monori admission, run title and marker are on protected
  main. `python3 scripts/n8n/release/install.py 7ABuDt86hgzrEh7d` only updates
  that existing ID. It does not create or activate workflows. Review the
  readback, failure handler and credential references before activation.
  Verify the next natural scheduled graph, not just the API definition;
  [duplicate schedulers have occurred](../../../docs/n8n/n8n-workflows.md).
  To pause or roll back, deactivate and drain first; never operate both
  clocks or replay saved executions. Keep the legacy bridge for its remaining
  users. Do not enable the parked incident workflow as part of this change.

## Deduplication and recovery

The PostgreSQL reservation commits **before** the GitHub request. The next
integer generation is a primary key: two readers of the same generation
cannot both win even if they saw different main tips. Separate unique indexes
protect every dispatch SHA and each `(run_id, attempt)` retry indefinitely.
The scheduler cannot edit or expire a claim. A new generation is accepted
only after the previous dispatch appears as a newer numbered main run with
the expected title, or the exact retry run advances its attempt. If that
evidence falls outside the first page the clock also stops. Conflicts are
idle, not authorization to send. There is no workflow static data or POST
retry. API errors before reservation leave the next tick to read afresh.

This provides at-most-once requests **not guaranteed delivery**. A lost
response, request rejection, crash after reservation, or ambiguous database
commit can block all later work, including different SHAs. Pause scheduling,
drain executions and compare the newest `monori_clock.claim` row privately
against GitHub run numbers, titles, attempts and times. Do not replay a node,
remove a claim, use a TTL or assume a missing run means rejection. If the
effect is still uncertain, stay paused. Only after independent reconciliation
and explicit approval may the database owner record `reviewed_at` on that
specific outstanding generation to unblock future work. This never frees
its unique key. A proven missing release requires an operator decision,
not an automatic resend. Reconcile again after restoring an older database.

Offline verification: `node --test scripts/n8n/release/*.test.cjs` evaluates
rendered graph edges and expressions with GitHub fixtures. Prefix with
`CLOCK_TEST_POSTGRES=1` to also race real inserts and test restart and grants
in a disposable, socket-only local PostgreSQL (`initdb`, `pg_ctl`, `psql` as
non-root). `uv run --locked python -m pytest -q scripts/n8n/release` checks
the installer and existing integrations. None is a live execution test.

## Parked repair integration

`--incident-only` is a separate, parked update path. See [publisher cutover](../../../docs/n8n/bot-publishers.md). Do not activate the parked handler for migration.

The following describes the disconnected incident handler. Only a failed code check
in a terminal run can create a repair. This includes fail-fast cancellations
with actual failed jobs but not a manual cancellation alone. The bridge records
the SHA and run in #852 and reuses a deterministic Canvas session. A published
PR ends authoring, not CI or review; verify the diff and checks before merging.
`resolved` is the consumed incident cursor, not a claim that CI passed. Terminal
blockers retain their explanation and release the cursor for future incidents.

## Canvas model

`ssh socrat-0 'python3 -' < scripts/n8n/release/provision_muse.py` provisions the dedicated `monori-release-muse-turbo` provider, LLM and agent without changing the active profile. It uses the existing LiteLLM provisioning authority on the operator host, creates an independent single-model virtual key and stores it in the `openhands-release-muse` Secret. Repeating the operation checks the model list and agent reference without sending a prompt. Stop on any ambiguous create; do not rotate an existing credential to retry. The agent has no GitHub credentials. A scoped publisher and a restricted authenticated trigger are separate requirements. Do not expose the Canvas session bootstrap to automation workers.

## Blocked repairs

Install the incident child first (`install.py --incident-only <existing-id>`), then reconcile the chart after review. The clock stays unchanged. `blocked` is a notification, never a journal phase or launch command. A terminal Canvas `FinishAction` may report `OUTCOME: infrastructure`, `OUTCOME: path_rejected` or `OUTCOME: publisher` on its first line to stop retries. Only mapped reasons leave the bridge. `published` never proves success: GitHub must show the expected PR or ready state. Missing markers and `unresolved` keep the existing retry budget. A journal comment deduplicates notification attempts, not confirmed Telegram delivery. Inspect the referenced run and session before recovery; do not reset the journal. Do not publish on behalf of the agent as evidence of an autonomous repair.

For Canvas `error` sessions the bridge reads the latest `ConversationErrorEvent`
via GET `events/search`. Transient LLM service, timeout, connection and rate
errors share three infrastructure retries per stage, after 5, 10 and 20 minutes
(measured from the error timestamp, checked on clock ticks). These sessions do
not consume the three completed repair attempts. A fourth outage, unknown error
or explicit stop escalates as infrastructure without launching another agent.
Session suffixes count all launches, not completed repairs. Inspect the event
code in Canvas; never paste its free-form detail into GitHub or Telegram.

Provision the alternate profile separately with
`ssh socrat-0 'python3 - --fallback' < scripts/n8n/release/provision_muse.py`.
The non-default `monori-release-v-deepseek-uc` profile uses a distinct
single-model LiteLLM key, concurrency one, and only terminal and file editor.
It routes through the Venice bridge, not the local GPU; never include private
records or credentials in tasks or diagnostics. On transient provider errors
only, the next deterministic retry alternates Muse Turbo and this alternate
profile. `muse-auto` shares the Muse backend and is not an independent outage
route. A completed unsuccessful repair does not switch providers. Preserve the
active personal profile, and never broaden the release profile on lookup failure.

## Publishing the operator compatibility review

Use a dedicated clean detached Homelab worktree at the reviewed main revision.
After verifying the pair, archive and live prerequisites in Monori's staged
promotion runbook, commit only `deploy/monori/stages/compatibility.json`.
Run `python3 scripts/n8n/release/publish_review.py` from the worktree root.
The helper publishes existing evidence, never grants approval. It handles a
concurrent Dev pin update or unrelated main advance by replaying only the
review commit and checking the remote blob. It never force-pushes. A changed
Monori chart, production pin, Prestable configuration or competing review
requires fresh inspection. Check the printed commit before migration; a local
commit alone is not delivery. Never reuse evidence for a new archive.
