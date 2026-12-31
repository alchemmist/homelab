# Monori release automation

`Monori release clock` calls `/clock` every five minutes. It checks GitHub
Release runs before reading main. During verification it inspects all job pages and requests cancellation only for a
failed check. After a successful graph and candidate, a failed `publish` alone
requests a rerun of that job and its dependents (two retries maximum). The same
clock sends `monori-release-control` with the run ID, attempt and SHA. Monori's
protected executor rechecks current state before acting. A queued or waiting
release, an operator cancellation and deployment failures cannot trigger a retry. On an
idle tick it sends a `monori-release` repository dispatch for the latest
unattempted main. Only after GitHub accepts the dispatch does it write a
receipt to #853 for deduplication while Actions indexes the run. Editing
issues does not trigger Release. No Actions write permission is needed. GitHub
pins its event SHA and verifies main still contains it; later pushes do not
replace or cancel it. Other failed or cancelled SHAs require an explicit manual
retry or a new candidate. There is no separate watchdog or train workflow.

Install only the clock with `python3 scripts/n8n/release/install.py 7ABuDt86hgzrEh7d`
after comparing live nodes, connections and settings. Keep the Release dashboard #853 open. The former #852 journal is retired. To pause new
admissions deactivate the clock; to stop a rollout cancel its Release run.

The clock ends after response validation. It does not call `/incident`,
launch OpenHands or create repair PRs. Failed checks still stop the Release.
Fix failures on main; the next eligible tick selects the updated commit.

## Parked repair integration

`--incident-only` requires an explicit `--http` or `--amqp` and matching private credential reference; see [publisher cutover](../../../docs/n8n/bot-publishers.md). Do not activate the parked handler for migration. The clock does not need either grant.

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

## Clock recovery

Only the serialized, receipt-deduplicated `/clock` request retries short
connection failures (five attempts, five seconds apart). A longer outage
waits for the next scheduled tick. Do not retry incident delivery or agent
launch at the HTTP node. Incident classification reads up to ten complete
100-job pages and fails closed on incomplete results.

Before dispatching, defer to active main Hotfix runs. Release admission
remains authoritative if a Hotfix starts after the clock check.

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
