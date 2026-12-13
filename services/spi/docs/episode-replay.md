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
