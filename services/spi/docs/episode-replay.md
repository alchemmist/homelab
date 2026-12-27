# Review queue replay and Job admission experiment

This is offline tooling for #960 and #972, **not** a worker feature flag.
No database, network, model, credential or GitHub client is needed. Use a private
export of issue comments (flat JSON array or `gh --paginate --slurp` pages).
Do not commit the input, post raw reports, or run the worker to reproduce it.

```bash
python3 services/spi/backend/episode_replay.py < "$PRIVATE_SNAPSHOT"
```

The command writes aggregate counts only. Duplicate IDs invalidate a snapshot.
It recognizes the steward bot's managed report and recovery headers, including
both captured PNG and unavailable graph variants. Attribution requires an exact
standalone Prometheus selector in an SPI Explore link. Ambiguous names, regex
queries and narrative references do not establish Job identity. Header matching
is a historical measurement convention, not an authorization mechanism.

## Baseline through comment 7666844155 on 2026-12-13

Of 2,500 comments, 1,388 were reports (62 critical, 209 high, 880 medium,
236 low and one unknown), 1,106 were recoveries and six were other records.
All 2,494 primary markers were distinct. This does **not** measure input retries:
`core.normalize` derives an episode from source, fingerprint or label digest,
and start time. Status distinguishes firing from recovery in the event key.
The store already deduplicates identical event keys before a paid analysis.

| Signal | Scoped reports | Scoped recoveries | Distinct report namespace/Job pairs | Adjacent report starts within 90 minutes on the same pair |
| --- | ---: | ---: | ---: | ---: |
| KubeJobFailed | 292 of 293 | 244 | 96 | 110 |
| SocratPrAgentWebhookRedeliveryFailed | 220 of 220 | 209 | 220 | 0 |

No exact report scope occurred in both families. The most frequent generic
scope accounted for 165 reports and 149 recoveries (the Thanos s1 volume
rehearsal, #979). Reuse of that name after TTL collection is **not** proof of
one Job UID. The 90-minute diagnostic window was chosen to expose hourly
recurrence. It crosses recovery boundaries and is not an admission threshold.
Never subtract recovery counts from reports to infer active incidents.

## What can be grouped?

`episode_policy.simulate` takes synthetic pre-inference observations in receipt
order. The decision ledger retains every marker. A timeline candidate requires
matching cluster, namespace, family, owner UID, Job UID, failure mode, impact,
evidence and low/medium input severity within 30 minutes of the first analysis.
The window never slides on repeats. High, critical, unknown, changed or
incomplete inputs remain independent. A resolution references its own episode,
not the latest Job with a similar name. An ambiguous marker collision aborts the
experiment; the caller must not suppress work on an invalid ledger.

GitHub comments do **not** supply verified UIDs, pre-model impact digests or
transactional episode state. The historical command deliberately cannot produce
an inference savings estimate. Fixtures test policy behavior separately. Future
shadow evaluation needs verified private facts, ordered durable receipts,
concurrent worker fencing, restart tests and review of missed escalations and
false merges. No production grouping, routing change, paging delay or retry is
permitted by this experiment.

## Durable offline batches

The [ledger](../scripts/episode_ledger.py) is a local experiment library, not
part of either runtime image directory. It does not import worker, store,
network or publication clients. Run from the repository root with a private
local directory (0700) outside Git. Only use trusted synthetic or approved
redacted `Observation` objects. Never open production databases or place
credentials, alert bodies, model outputs or journal lines in these fields.

1. `create(path)` exclusively creates a 0600 SQLite file and returns a random
   run ID. Retain the ID and ordered source offsets outside the ledger. Never
   regenerate a missing ledger automatically. Use a new experiment for a new
   source, changed policy or reordered input. If creation fails or stops before
   returning an ID, treat any reserved file as incomplete. Leave it in place
   for inspection and choose a fresh path. Creation never unlinks a path that
   might now belong to another run.
2. `record(path, run_id, offset, batch)` uses zero-based source positions.
   Assign positions before worker dispatch, **not** by completion order or
   timestamp. A gap fails; wait for its predecessor. Two writers serialize
   read, simulation and append under one SQLite immediate transaction.
3. Retry an uncertain local commit with the same ID, offset and observations.
   Identical overlap returns the original decisions without extra receipts.
   A new offset containing the same exact event is instead a delivery duplicate.
   Conflicting markers or offsets abort the whole batch. If a redelivery has
   changed facts including the timestamp, do not reinterpret it as identical.
4. Review the returned decisions only as hypotheses. They are **not** work
   authorizations. A returned `analyze` on an offset retry is still the original
   decision; never invoke a provider or POST based on this library.

The ledger replays the complete local prefix under lock on every batch and
compares earlier decisions before committing. Use bounded datasets and batches,
not single-event calls on an unbounded stream. It checks continuity and stored
size but does not detect rollback to an older consistent file or authenticate
input. The run ID guards against mixing experiments, not distributed leadership.
Busy errors and invalid history must stop review, never suppress an alert.

`uv run --locked pytest -q tests/medium/test_spi_episode_ledger.py` covers
writer contention, partial overlap, transaction interruption, escalation,
recovery after reopening, and a synthetic 209 high / 62 critical / one unknown
mix with shared scope. All 272 distinct priority inputs require independent
analysis. This mirrors counts, **not** historical evidence or an estimate of
savings. A real shadow comparison still needs verified facts and independently
reviewed incident labels before any change to live admission.

## Independent shadow review (#960)

Freeze a bounded, complete receipt sequence and its policy revision privately.
Before inspecting decisions, have reviewers assign one `Review` per unique
firing marker: incident pseudonym, independently assessed priority (`ordinary`,
`high`, `critical`) and whether that receipt requires fresh analysis. Mark the
first firing of each incident positive, including incidents already active at
the boundary. A later impact change may also be positive. Resolve disagreements
before scoring; do not infer labels from the model or use a partial export.

Call `services.spi.scripts.episode_review.score(events, labels)` locally with
the ordered `Observation` list, including redeliveries and recoveries. Compare
`unique_firings` (analyze-each baseline) with `analyze`, not actual paid calls.
For each human priority, positive means the policy chose analysis. TP/FP are
required/redundant analyses; TN/FN are acceptable/missed analyses on timeline
links. `false_merges` counts links across human incident boundaries and can
overlap FN. A same-incident escalation can be missed without a false merge.
Zero samples in a priority row mean no evidence, not perfect recall.

Keep inputs private and report aggregate counts only. Stop on any missing
coverage, false merge or missed escalation. Passing synthetic checks does not
establish historical accuracy, delivery, savings or authorization to suppress.
