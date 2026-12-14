# PostgreSQL maintenance stop conditions

[#963](https://github.com/alchemmist/homelab/issues/963) · pg-common, its
hosts and relay dependencies. **Blocked.** This is an operator checklist,
not an admission controller or approval. Current asynchronous promotion
can race the operator. Do not start maintenance while that remains possible.

## Required evidence from one uninterrupted maintenance epoch

1. Verify an independent restore including matching application keys and
   record measured recovery time and last recoverable commit. Inventory the
   writer and every eligible candidate by system identifier, instance UID,
   timeline history and role. Check writer and candidate paths to the actual
   API lease endpoint, renewal timestamps and relay dependencies continuously.
   A workstation readyz check is insufficient.
2. Prove an enforced write fence for **all** clients, including pooled sessions,
   workers, scheduled jobs and retries. Verify existing transactions drained,
   prepared transactions accounted for and no second writer can accept writes.
   Require a tested interlock against automatic stale promotion throughout;
   stopping one standby or starting smart shutdown is not a fence.
3. After the last acknowledged commit, verify WAL is flushed through that
   commit (including asynchronous commit clients). Record the writer's final
   `pg_current_wal_flush_lsn()` as F. On each eligible standby verify recovery
   active, replay not paused and `pg_last_wal_replay_lsn()` >= F on that same
   timeline and system. Compare as `pg_lsn`, never strings. Recheck writer,
   fence, F and renewal continuity before proceeding. Received WAL is not replay.
4. Abort on missing or stale evidence, changed membership, advancing F, a lease
   gap or an unexpected promotion. Keep writes fenced pending incident review;
   do not rewind or reseed divergent copies. Before release require exactly one
   writer, proven ancestry through F, old writer isolation, correct client routing
   and owner acceptance. Reverting this document changes no cluster policy.

## Acceptance tests in an isolated rehearsal only

Use synthetic commit receipts outside the database. Repeat for required
synchronous durability without async fallback and for async with an enforced
stale-candidate veto. Record write unavailability and receipt loss separately.

| Fixture | Required result |
| --- | --- |
| F `1/10`, replay `1/F`, receive `1/10` | Block even though transport caught up |
| Replay `1/11` on a sibling fork before F | Block despite numeric ordering |
| Equal replay, then an existing session commits during smart shutdown | Invalidate epoch; no stale promotion |
| Lose writer lease access during drain while candidate can reach API | No acknowledged commit missing; no dual writer; block maintenance |
| Equal replay, all gates stable, old writer isolated | Verify all receipts on successor before release |

## Divergent branch reconciliation

Preserve both histories, WAL and manifests before reuse. With separate approval,
verify checksums on independent copies. Require a compatible pre-fork base,
system ID, timeline history and continuous WAL through each target; stop if
any are missing. In two disposable, network-isolated environments with no
production credentials, archive pushes, subscriptions, workers or outbound
hooks, restore each branch from the common base to its own explicit timeline
and verified end point. Verify actual replay endpoints before comparing.

Compare UTC creation buckets and transaction visibility on read-only clones.
Privately match execution and outbox records to external acknowledgements by
stable business keys; sequence IDs can be reused across branches. Distinguish
old-only, new-only, conflicting, matched and unknown effects. Report aggregate
counts and uncertainty only. Never replay a workflow as verification. Any
repair requires separate owner review and a tested reversal procedure.
