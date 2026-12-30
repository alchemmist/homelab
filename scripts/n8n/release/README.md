# Monori release automation

`Monori release clock` runs every five minutes. It calls only the authenticated control port of `release-bridge` and invokes `Monori release incident` by ID. Idle ticks use a separate read-only health path with no messaging, publication or inference. The second workflow also verifies the journal and Canvas profile every 30 minutes. The alert uses the run number in its stable card identity; Telegram renders summary rather than description, so both contain the run and repair links. Voice is reserved before attempting delivery. A failed speaker request is not retried automatically.

The bridge edits the body of Monori #853 once per UTC slot to wake the protected watchdog without storing a GitHub Actions write token in n8n. GitHub serializes pushes, heartbeat events and fallback checks. The watchdog inspects the active train and publication, and dispatches only through normal protected admission. Hosting queues can still delay execution. The five-minute interval is a check cadence, not a deployment deadline.

Issue #852 is the journal (`RELEASE_JOURNAL=852`, `RELEASE_WATCH=true`). Never close either control issue. Do not copy tokens or raw logs into their bodies. While a run is present, releases pause. `fix` and `review` are requests for separate deterministic Canvas conversations. `authoring` waits for `release-fix-<run>`; `reviewing` waits for human merge. `link` updates the original alert without opening a review session on an already closed PR. A merged repair releases the hold on the next check. A closed unmerged repair, unsupported change, stopped agent or infrastructure failure requires operator review. Inspect the exact run, branch and session before intervening. Do not reset the journal to silence a failed check.

The agent can publish bounded server and web changes via the bridge, but cannot merge or change workflows. The control route accepts no prompt, GitHub path or repository argument. Its separate n8n header credential is created once with `provision_control.py`; neither the Canvas key nor the publisher token is imported into n8n. Deployment is via the OpenHands chart. Inspect Argo health and use `install.py` only with the explicit workflow IDs to update existing workflows. Use `--incident-only` to leave the clock untouched. Keep the existing private n8n key and credential references out of Git.

Offline verification: `node --test workflows.test.cjs` and `python3 -m unittest discover -s . -p test_bridge.py` from this directory. Live checks should inspect normal executions, not replay production incidents. To suspend dispatch set `RELEASE_WATCH=disabled` and pause the clock; the legacy train schedule is independent and must be considered separately.

## Canvas model

`ssh socrat-0 'python3 -' < scripts/n8n/release/provision_muse.py` provisions the dedicated `monori-release-muse-turbo` provider, LLM and agent without changing the active profile. It uses the existing LiteLLM provisioning authority on the operator host, creates an independent single-model virtual key and stores it in the `openhands-release-muse` Secret. Repeating the operation checks the model list and agent reference without sending a prompt. Stop on any ambiguous create; do not rotate an existing credential to retry. The agent has no GitHub credentials. A scoped publisher and a restricted authenticated trigger are separate requirements. Do not expose the Canvas session bootstrap to automation workers.

## Blocked repairs

Install the incident child first (`install.py --incident-only <existing-id>`), then reconcile the chart after review. The clock stays unchanged. `blocked` is a notification, never a journal phase or launch command. A terminal Canvas `FinishAction` may report `OUTCOME: infrastructure`, `OUTCOME: path_rejected` or `OUTCOME: publisher` on its first line to stop retries. Only mapped reasons leave the bridge. `published` never proves success: GitHub must show the expected PR or ready state. Missing markers and `unresolved` keep the existing retry budget. A journal comment deduplicates notification attempts, not confirmed Telegram delivery. Inspect the referenced run and session before recovery; do not reset the journal. An operator can publish the verified fix as a draft on the expected branch; the watchdog then advances to review.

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
