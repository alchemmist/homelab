# Workshop seed, not a live writer switch

The `thanos` Application serves a new private TLS S3 API from the retained
`socrat-1` volume; `workshop-s3/` is separate from the 5m seed and tests. No
Ingress, production Query, sidecar, Compactor or cleanup job points to it.
A dedicated immutable `thanos-warm-root` Secret was created once; do not
regenerate on upgrade. Keep credentials and cert-manager recovery material in
the approved backup path. Single-drive RustFS has no parity or redundancy.

`thanos-workshop` was created through the authenticated TLS API. The seed Job
on 0 mounts the raw host directory read-only and receives only 4h, exact-key
HEAD/PUT/GET capability URLs (no list, no DELETE, no admin key). A short-lived
signer on 1 creates those in a private exec pipe. Do not print the capability
Secret. The worker validates the service certificate against the private CA,
rate-limits uploads to 24 MiB/s, publishes meta.json last, never replaces an
existing object and reads every object back over HTTPS to compare SHA-256
against the source. Compared data includes chunks and indices, not just meta.
The job fails on errors; no production dependency on the Job succeeding.

`start.py --run` starts an explicitly requested batch in context Socrat. A
repeat spends time hashing existing objects but refuses mismatches. Any failure
or source block changing/deletion mark during a run requires review, not deletion
of existing objects. A partial block lacking meta.json is not accepted history.
Completed active blocks only: root-level markers and state, existing marked
blocks, concurrent changes and partials require final reconciliation. This
is intentionally *not* a bucket mirror or a verified complete backup.

2026-11-21: `warm-raw-seed-8262c4fd` submitted 121 files / 49,808,643,568
bytes. First block upload and downloaded content verification observed. Check
`kubectl -n cattle-monitoring-system logs job/warm-raw-seed-8262c4fd` and Job
completion before claiming the whole batch. No worker logs contain URLs or
credentials. Job and its capability Secret are garbage-collected after TTL;
retain acceptance evidence separately. Keep source directories and TSDB/WAL.

Before cutover: reconcile the delta and deletion markers at a stable writer
boundary, verify an independent restorable copy, and strictly compare queries
from an isolated destination Store with the old Store. Create bucket-scoped
production identities and CA-only trust for each role (no root in consumers).
The current filesystem cascade reads local block files. Adapt and verify its
1h copy, coverage checks and deletion handling against the new bucket before
activating a new compactor or retiring old data. Separate 5m history must not
be merged blindly. Verify the first natural new shipper upload, catch-up and
hourly cascade, then plan a distinct storage reclamation window.

## Live reconciliation and read gates, 2026-11-21 18:02–18:11 UTC

* First batch completed in 55m: 121 files, 49,808,643,568 bytes, manifest digest
  `032f8fd38e5cd0ce045635cfd7c5284d15364a7e95f226bae89e8c7abb528e72`.
  `start.py --run --delta` added the two newly completed blocks in
  `warm-raw-seed-74f60ab9` (9 files, 2,194,402,123 bytes; SHA-256 readback).
* Four previously seeded blocks became compaction inputs. A live source mark,
  same external labels/resolution, covering time range, source ULID inclusion,
  and an independently readback-verified replacement were checked before copying
  the existing marks. Replacement `01M7ZM0RM7VYX7YXF18KSKV0SM`; marker-only
  Job `warm-raw-seed-da3b8a77`. No new source deletion decisions or object
  deletes. Do not copy marks for absent blocks. `delta.py`: 118 active files,
  zero missing, extra active, or size mismatches. This is a moving snapshot;
  `delta.py` alone does not prove content integrity.
* `bootstrap_reader.py` provisions a separate read-only/list-workshop identity
  with verified `mc`, private TLS and no root credentials in Store/Query.
  `compare.py` uses two separate single-endpoint Queries, no dedup, no partial
  answers. `warm-workshop-parity-rpl7s` after the marker pass matched all 11
  nonempty historical windows of `up` (7 with 5m permitted, 4 raw-only).
  This samples real queries; it is not exhaustive series validation.
* `bootstrap_reader.py --run --synthetic-hour` and `hour_probe.py` use a
  **different bucket and reader** and only synthetic output of the earlier
  block drill. Actual Thanos replicate on node 3 pulled the 1h block over TLS
  from node 1, skipped 5m inputs, verified index/chunk/meta SHA-256 on 3.
  `warm-hour-pull-rkmb5` completed. Destination was emptyDir, NOT the production
  hour shelf. No production compaction, writes to the hour shelf, or change to
  the live shipper. Implement production copy/confirmation/retention coordination
  before cutover; do not assume a passing transport drill is a cascade rollout.

## Production switch, 2026-11-21 18:18 UTC

The sole Prometheus on 0 now ships over verified TLS with a workshop-only
Put/Get/List identity (no Delete); it no longer mounts the old raw directory.
Same retained TSDB PVC UID `97a31a0a-b498-42a6-be10-1cab44673c41`, WAL replay
and all 17 previously journaled block IDs retained across the operator restart.
Never reset the journal to force a test upload. During restart the fresh Query
briefly had no data; do not infer uninterrupted scraping from historical parity.
Raw Store moved to 1, read-only workshop identity. Production strict Store-only
controls after cutover: raw `up[5m]` at 1795132800: 98 series/hash
`e9c8e124251d9191`; 5m-permitted per-job count at 1793577600: 8 series/hash
`fc52a22761d5b465`; nonexistent Store negative controls empty. Single workshop
Compactor on 0 uses its existing local work directory, S3 bucket-scoped identity
and a 48h physical deletion delay, with time-based retention disabled for now.
Existing marks can age out on the normal compacted-block cleanup path. This is
not a promise to retain *redundant* compaction inputs forever. A transient S3
refusal on pod startup cleared; initial metadata sync then succeeded. Check
`thanos_compact_halted`, compaction passes and object pressure continuously.

The regular `thanos-cascade` now runs on 3 at :30 (no service-account token,
no legacy scaling call, read-only S3 identity). It stages only eligible complete
unmarked 1h blocks, checks every downloaded SHA-256 by rereading disk, fsyncs
then atomically publishes with no replacement. Existing conflicting blocks fail
closed. It does not expire raw/5m data or delete S3 objects. In the isolated
real two-pass `s3-hour-copy-check-dqdz7`, index, chunk and metadata matched the
source fixture SHA-256s. A zero-candidate scheduled run does not prove a real
hourly block arrived. Keep the legacy 5m reader on NFS; old raw directory is
now a retained recovery copy (not blank space or a live destination).

`warm-natural-shipper-ngvx2` watches the production journal for up to 3h from
cutover and verifies the first new local TSDB block vs the S3 object metadata,
index and chunk bytes. Its deadline/Ready state is not evidence; inspect the
verification container log and Job completion. Never count the seed as a new
shipper upload. If this gate fails, diagnose before the 12h local TSDB buffer
expires. After any new writes, rolling back just a Secret or values file is
not a lossless rollback: preserve both stores, account for journaled ULIDs and
reconcile the delta first. Do not delete the old archive, shrink retention, or
turn on age-based pruning merely because these rollouts are Healthy.

18:30 UTC production checkpoint: `thanos-cascade-29921430` completed on its
natural schedule on 3 (0 eligible hour blocks; no source mutation). Compactor
synced 16 metas and completed a compaction iteration on 0. Metrics distinguished
48.44 GiB of warm backing directory on 1, 49.58 GiB retained raw and 10.60 GiB
Prometheus TSDB on 0. For a single `node-exporter` series on 0, the largest gap
across the restart was 10s (5s cadence); this is not a no-loss audit of every
series. Shipper uploads since restart = 0 at this checkpoint. Natural journal
verification remains outstanding; do not reclaim the retained archive yet.

## S5 transfer contract

`Transfer.run` in `scripts/thanos_migration/transfer.py` joins staging and
readback. This is a library, not a deployed worker or permission to resume an
old Job. Do not mount production writer keys. Use a private, capacity-checked
workspace per reviewed batch, an independent live `HealthLease`, pinned TLS
clients and a single-attempt, exact-key transport. Its PUT adapter must stream
bounded reads until EOF, enforce Content-Length, SHA-256 and `If-None-Match: *`,
and never retry a write. Verify those semantics on an isolated test bucket
before permitting creation. Do not use a generic retrying SDK as that adapter.

Approve only data keys from a fresh inventory of complete unmarked source
blocks. The refresh callback must reject changed eligibility and return fresh
source and destination `(length, quoted ETag)` pairs, using `None` for a
confirmed destination absence only. Timeouts, authorization failures and
ambiguous responses must raise. Verification-only mode still writes private
local staging files and receipts. Enabling `create=True` requires a separate
reviewed grant for missing objects. The upload reader alone paces PUT at a 2 MiB/s ceiling per serial worker;
do not add another throttle in its transport. It charges actual bytes returned,
not the requested buffer length. Transport overhead can reduce throughput.
Staging and readback are paced separately; budget for overlapping work.

On conflict or an uncertain PUT, stop and inventory again. Never overwrite or
delete a candidate object. The transfer rechecks both versions after readback and before writing a new
receipt. An aborted check publishes no new proof. A prior receipt is historical
evidence only; resume always repeats the destination GET and final checks. Reuse staged evidence
only for the same source version. Any later change or failed final check keeps
the block pending. Even a successful batch does not authorize metadata
publication, writer cutover, compaction, or source cleanup.

### Independent grant issuer

Run `BatchIssuer` only on the trusted side of an authenticated, run-scoped
channel. The `ScopedDestination` callback in the worker must be a remote stub,
not the issuer itself. Do not mount signing credentials, the approval manifest
or the observer's write path in the worker. Use a candidate-only, path-style
S3v4 signer. Build the scope from independently verified source versions and
staging digests, never from requester-supplied headers or worker receipts alone.

Each approval is read-only unless explicitly granted creation. Before signing,
refresh both versions, reject new markers or changed eligibility, and treat
only confirmed absence as a missing destination. An outage is not absence.
Authorization requires independent health before refresh, before signing and
before returning the grant. Return URLs via a private channel only; never log
them. A grant expires after ten seconds but is not a revocable lease or a
single-use token. Keep checking worker health through the transfer. On any
uncertain write stop and re-inventory rather than issuing a replacement PUT.

### Recovery window before migration

`RecoveryWindow` is a passive decision check, not a worker lease or a live
observer. Start a new instance per run. Feed it independent authentication,
Grafana query, alert receipt, database, etcd, VPN, API write, disk budget and
probe-history results. Use the actual observation times, not the time cached
results were read. Missing evidence is a veto, not implied success. Supply an
empty sample on collection failure. Never infer disk approval from a Ready
node or the absence of Kubernetes DiskPressure. A firing workshop capacity
warning requires a separate capacity review before any migration load.

Every signal must be affirmative and no more than eight seconds old, with
no more than eight seconds between evaluations. Require 30 continuous minutes
on both wall and monotonic clocks. A veto or an observation gap restarts the
window. The check neither issues credentials nor writes a lease. An independent
operator-controlled publisher and the run-scoped worker lease remain required.

### Inventory triage

Run `reconcile_block` on each source `meta.json` with complete, paginated
listings of both buckets. Compare the listings again at the end and discard
the plan on drift. The plan checks the declared segment sequence, exact data
file set and sizes. It excludes every marked block, including no-compact and
no-downsample cases. Review these separately; they may still serve history.
Track destination-only block IDs separately and never delete them during
reconciliation. Neither `present` nor `missing` establishes object identity,
lineage, permission to copy, or readiness to publish metadata.

### Streaming comparison of existing data

For independently approved `present` keys, `readback.compare_existing` takes
`(key, size, source_etag, destination_etag)` and two read-only clients. Run it
serially with the same independent health lease and eligibility refresh as
`Transfer`. Refresh must raise on markers, loss of eligibility or ambiguous
responses. Disable client retries. Both reads use `If-Match`, with one stream
at a time paced at 2 MiB/s. Budget twice the object size in network traffic,
but no local payload space. Use a private local evidence directory.

The comparison rechecks both versions before, between and after the reads.
Only matching SHA-256 values yield a receipt. A receipt proves byte equality
for those versions only, not healthy TSDB chunks or safe metadata publication.
It is not a trusted source for issuing write grants. Do not compare quarantined
blocks or start a bulk read while the capacity or recovery veto is active.

### Private grant channel

`channel.RemoteGrant` implements the worker callback for `ScopedDestination`.
On the trusted side, pass each accepted connection to `serve_one` with the
worker peer and a run-specific `BatchIssuer`. Never place the issuer in the
worker. The channel is a library, not a deployed listener or authorization to
run. Use a private, bounded listener with no public ingress. Keep admission,
lease renewal, approval and signing outside the worker's control.

Provision separate short-lived TLS identities per role and run. Require CA
validation on both sides, server hostname validation on the worker, and the
other role's independently provisioned SHA-256 DER leaf fingerprint. Do not
reuse peer certificates or run IDs. Do not enable TLS key logging or log
request bodies, responses or exceptions containing capabilities. Use one
request per connection, no retries. A denied or lost exchange stops the batch;
a timeout does not establish that no grant was issued. A grant is still valid
until expiry. Never retry an uncertain create.

### Single-object read-only check

`python -m scripts.thanos_migration.check_object` is a one-shot verifier for
an independently reviewed existing pair, not a transfer or a deployed Job.
Use an isolated runtime with a reviewed boto3/botocore installation (tested
with boto3 1.44.23). Never install packages at Job startup. No arguments,
ambient AWS credentials, metadata service, TLS key logging or automatic Job
retries. Restrict egress to DNS and the two workshop endpoints.

Mount these inputs read-only, with separate reader identities:

- `/source/objstore.yml` and `/candidate/objstore.yml`: JSON object-store
  configs for the exact TLS endpoints, with access only to LIST and GET.
- `/trust/ca.crt`: workshop CA bundle.
- `/review/object.json`: operator-owned JSON containing `run_id`, `key`,
  `size`, `source_tag`, `candidate_tag`, `metadata_tag` (quoted ETags), and
  `metadata` (the complete source meta document fetched at `metadata_tag`).
  Never derive this review from worker output alone.
- `/observer/health.json`: the live run lease, renewed independently through
  a directory mount that observes replacement, not a frozen subPath.

Only `/evidence` is writable, private and unique to the run. The verifier
accepts one complete list page per block and marker prefix. Truncation,
repeated requests, missing data or version drift stop the run. It performs
three inventory checks and one pinned data read per store. A successful exit
prints the verified byte count; failure must not trigger automatic resubmission.
The recovery and capacity vetoes still apply, including to read-only checks.

### Suspended Kubernetes comparison

`python -m scripts.thanos_migration.check_job RUN REVIEW_SHA256`
only renders a Kubernetes List. The review digest is 64 lowercase hex characters;
the review digest covers the exact bytes of `object.json`, including any final
newline. Use a unique lowercase run ID for each attempt. The renderer does not
contact the cluster. It cannot unsuspend the Job, create storage, mint a lease
or authorize writes. Keep it outside automated reconciliation and pruning.

The Linux amd64 verifier from `afd206ecbd9ac608ab3c2b682d791b7cf76aea20`
was published to private Harbor as `homelab/thanos-check`. The renderer pins
the registry manifest digest, not a local ID or mutable tag. Require the
namespace-local, dedicated pull-only `thanos-check-harbor-pull` Secret before
admission. Do not copy another workload's credentials. Review the registry
scan, recheck the digest and verify the actual pull before release. Do not mount
executable scripts, an approval signer or a Kubernetes API token. The two
existing store ingress labels admit traffic, not write permission. Review all
additive NetworkPolicies and enforce the run policy before admitting a pod.

Provision an immutable `s5-check-RUN-review` Secret and two distinct private
claims `s5-check-RUN-observer` and `s5-check-RUN-evidence` on socrat-5. Verify
UIDs, filesystem ownership, available space and isolation before release. Never
reuse a storage, compactor or archive volume. Only evidence is writable by UID
65532. The lease directory must allow that identity to traverse and read but
not write. Use a different trusted publisher UID and a dedicated directory
with setgid group 65532 for atomic 0640 lease files. Both pods must see atomic
replacement on the same filesystem. Do not use a Secret refresh as a clock.

`publication.LeasePublisher` belongs only in the trusted observer. A new
instance writes a denial and discards all prior history. Supply independently
collected `Observation` values to `update`; pass an empty sample on collection
failure and call `deny` before shutdown. Stop on any publication failure and
require a fresh recovery window after restart. A positive lease ages from the
oldest evidence, not publication time. Loss of the observer leaves at most the
remaining ten-second lease lifetime. This is not a collector or an automatic
start signal. Never reuse synthetic signals, override the capacity veto or
unsuspend without independent operational approval. The worker checks both
`CHECK_RUN_ID` and `CHECK_REVIEW_SHA256` before opening either store.

### Local verifier image build

Use a clean checkout and a local copy of the exact `linux/amd64` Python base
in `check-image/Dockerfile`. The build context must contain **only** the
listed source modules, the recipe, the lock and verified wheels, never this
whole checkout, cluster material, review inputs or evidence. From the repo
root with Bash and pip available:

```bash
set -euo pipefail
image=deploy/storage/thanos-warm-seed/check-image
context=$(mktemp -d)
mkdir -p "$context/$image" "$context/scripts/thanos_migration"
cp "$image"/{Dockerfile,requirements.txt} "$context/$image/"
cp scripts/thanos_migration/{check_object,health,inventory,readback,receipt,source,stage}.py "$context/scripts/thanos_migration/"
python3 -m pip download --only-binary=:all: --require-hashes --no-deps \
  -r "$image/requirements.txt" -d "$context/wheels"
docker build --platform linux/amd64 --network=none --pull=false \
  -t localhost/socrat-check:local -f "$context/$image/Dockerfile" "$context"
```

Only wheel retrieval needs access to a package index. Re-lock reviewed version
changes with `uv pip compile --generate-hashes --no-header --no-annotate` and
rerun the dependency audit. Test the final image under UID 65532, with a
read-only root, no capabilities, no external network and disposable synthetic
inputs. Without a review or a lease the command must exit 1 with only
`comparison stopped` on stderr. A successful synthetic check is not production
approval. Do not pass a local image ID as the Kubernetes registry manifest
digest. Publishing, pinning and admitting an image remain separate steps.

### Passive preflight

`python -m scripts.thanos_migration.preflight` reads only Socrat kubelet
filesystem statistics, aggregated failure events, CronJob statuses, identity
Deployment counts, CNPG status and Prometheus peer histograms. Current replicas and an aligned primary
are not end-to-end authentication, VPN or SQL checks; those remain missing.
It emits no Secret contents, never reads S3 and always exits nonzero. A false
check means a veto or unavailable evidence. The 120 GiB conservative observer
floor is distinct from the 50 GiB workshop warning. A past successful CronJob
does not cover a later failed run. An empty or incomplete observation cannot
establish continuous health. This command deliberately has no lease output:
all missing signals require independent checks before a live run.

### Trusted comparison preparation

`prepare_review.prepare` runs outside the worker with two independently
configured read-only clients and an external health gate. Supply a proposed
`Review` with the exact key, size and three previously observed ETags. The
proposal's metadata is ignored. Preparation lists both block and marker
prefixes twice, reads only the pinned source `meta.json` (512 KiB maximum),
and rejects inventory drift. It returns private `object.json` bytes, not a
lease, write permission or proof of payload equality. Independently review
those bytes and bind their exact SHA-256 to the suspended Job. Do not log or
commit them. The caller owns client shutdown, TLS and request restrictions;
never substitute the passive preflight report for the independent gate.

### Operator-only source image inventory

On `socrat-1`, after reviewing `scripts/thanos_migration/image_inventory.py`,
run `sudo -v && python3 -I -B scripts/thanos_migration/image_inventory.py`
from a trusted checkout. Python runs as the operator. Only the fixed K3s CRI
`images` and `ps -a` queries use noninteractive sudo. No new sudoers rule,
privileged pod, credentials in chat or container runtime socket grant is needed.
The report requires matching snapshots, considers stopped containers, and
excludes images without an explicit false pinned flag from the unreferenced
subtotal. Share only the aggregate JSON, never raw CRI responses.

Nominal bytes do not measure unique layers, unpacked snapshots or recoverable
space. A missing container reference says nothing about workload templates,
rollback needs, sandbox images or future pulls. This report does not authorize
image removal, policy changes or migration load.

### Final unpublished block comparison

`block_check.compare_block` is a read-only library for a separately approved
complete block, not part of the one-object image. Supply the reviewed block ID,
source metadata ETag and an exact mapping of index/chunk keys to `DataVersion`
(size, both ETags and an independently trusted SHA-256). Never derive approval
from worker receipts alone. Use separate endpoint-restricted, TLS-verified,
read-only clients without retries and an independent live gate. The caller
owns client shutdown. All capacity and recovery vetoes still apply.

The check reads the pinned source manifest and streams both bodies for every
approved key serially at the existing rate limit. It repeats both block and
marker listings after every pair. A returned byte count counts data once,
not network traffic; any exception invalidates the entire attempt. There is
no metadata publication, persisted success or implicit resume. Listings are
not an atomic snapshot. A passing comparison does not establish TSDB chunk
integrity, historical query parity or permission to switch or delete stores.


### Passive etcd latency veto

`etcd_peer_latency` uses the current server IDs on voters 0, 2 and 4, not
historical peer IDs. Require six directed paths, fresh input samples and a
finite five-minute p99 estimate below 250 ms on each path. The limit is a
conservative migration diagnostic, not an etcd service objective. A missing
path, duplicate identity, NaN on a current path or query warning vetoes the
check. Ignore retired peer IDs only after matching all current pairs. Do not
infer a healthy quorum, write availability or migration permission from a
passing latency check. Independent etcd evidence is still required.

### One missing object

Use `pilot.missing_object_refresh` separately on the trusted issuer and worker
with their own read-only clients and health gates. Supply one reviewed key,
its exact source version and the reviewed source metadata ETag. Construct both
callbacks before staging. The first two snapshots must agree that the key is
missing from a private, unmarked candidate. After that only that key may appear;
its observed version cannot change or disappear. An observation error closes
that callback. An uncertain transfer requires a new inventory, not a retry.

The callback supplies observations to `BatchIssuer` or `Transfer`, not grants.
Keep the independent digest, explicit create permission and signing identity
on the issuer only. A successful readback still requires separate whole-block
verification. This library does not deploy a worker or change production routing.

### Source reserve for one streaming comparison (2026-12-15)

`comparison_source_disk_only` is a separate passive S1 capacity assessment
for the read-only, 900-second S5 verifier. It streams one existing object from
each endpoint, stores no payload on S1 and writes evidence only on S5. Do not
use this result for staging, PUT, retries, bulk reads, volume rehearsal,
compaction or cutover. The general `checks.disk_budget` retains its 120 GiB
floor. Neither result grants access or suppresses the 50 GiB warning.

At 13:00 UTC, 49 hourly observations of the S1 root filesystem showed a loss
of 7.231 GiB over 48 hours and a worst rolling daily loss of 4.342 GiB.
Reserve the 15 GiB kubelet soft eviction threshold plus four days at 5 GiB/day
rounded up from that loss: 35 GiB minimum. This is a buffer, not a forecast.
Reassess before use if the filesystem, eviction policy or growth regime changes.
Require both a fresh kubelet reading and the last hour on the specific S1 root
device above or at that floor. Reject a drawdown of 1 GiB or more even if space
later recovered, gaps over 20 seconds in the retrospective series, ambiguous
series, and either latest observation older than eight seconds. Recheck through
the entire run. The independent recovery window still requires every live
signal, S5 workspace review and an operator-controlled lease; never substitute
this diagnostic for the observer or relax freshness to compensate for lag.

## Cold relocation: preparation and source stop

`warmColdMove: source` keeps the serving chart unchanged. These stages are
not a transfer, a target start or a retirement mechanism. Use separate GitOps
revisions, never advance more than one stage at a time. Helm cannot enforce
transition order. The hold on the raw compactor stays in place. Do not start
while a voter is unavailable or the independent recovery checks are failing.

1. `prepare` declares only `thanos-warm-s5-cold-v1`, a new retained `local-hdd`
   claim. Never reuse the partial S5 candidate, compactor workspace or TSDB.
   Expect Pending until a separately reviewed S5 consumer binds it. Verify the
   new PV UID, reclaim policy, node affinity and mounted device against
   `docs/platform/storage/storage-tiers.md`. Reject preexisting contents.
   Verify the exact RustFS build can restore an isolated cold copy including
   its internal metadata and identities. Budget actual source bytes, verified
   transfer throughput, full readback and rollback before stopping anything.
2. `drain` suspends both warm CronJobs. It does not kill existing Jobs. Wait
   for all active runs and any other marker writers to exit. Verify fresh
   uploads, the local TSDB's oldest unshipped block and remaining retention.
   Record the last confirmed upload, source PVC UID and a private recovery
   snapshot. Leave the S5 Prometheus process, WAL and shipper journal intact.
3. `offline` additionally scales only `thanos-warm-api` to zero. Historical
   reads and shipping can fail until service resumes. Check there is no Pod
   using the source claim, no endpoint and no other writer. Never copy a live
   RustFS tree. Mount the stopped source read-only. Require an authenticated
   private transfer, full path/metadata and SHA-256 comparison, isolated restore
   and strict Store parity before considering a separate writer cutover.
4. Abort before the measured local retention deadline minus the full recovery
   and catch-up budget. Before any target writes, stop and unmount copy workers,
   return to `drain`, verify source TLS, Store reads and shipper catch-up, then
   `prepare` to resume schedules. Watch for missed executions on unsuspend.
   After target writes, never switch back without a reconciled delta. Neither
   rollback nor a successful copy authorizes deletion or pruning of either PVC.

### Stopped tree stream and isolated restore rehearsal (17 December 2026 UTC)

`scripts/thanos_migration/cold_tree.py` is the payload layer, not a transport
or an admission decision. `digest` sends canonical records and file bytes;
`receive` exclusively creates the destination root, fsyncs the tree and
reopens every file to compute a separate SHA-256. Require matching private
sender and receiver receipts. A trailer is not authentication. Use exclusive
mounts, a physically read-only stopped source, a new empty destination parent,
UID/GID 10001, authenticated bounded transport with clean EOF, and a live
independent lease guard on **both** workers. Never use an always-true test
guard outside isolated fixtures. A guard must return exactly `True`; a failed
read, expired lease or interrupted stream leaves a rejected destination, not
an invitation to overwrite or serve it. Readback can hit filesystem cache;
it does not prove physical durability or TSDB validity.

The observed contract is directories 0755, regular files 0644, no hardlinks,
no nested devices. Compare nanosecond mtimes and native SELinux labels; never
write labels supplied by a peer. Reject other xattrs, symlinks, special files
and unexpected ownership. Include hidden RustFS state, event directories,
fixture buckets and every marker. Verify the source inventory again offline.
The 06:36 live metadata-only sample counted 7,509 files, 3,492 directories,
146,790,290,216 logical bytes and no multiply linked regular files. This is
not a frozen inventory. A sustained 8 MiB/s would need 4.86 hours for payload
alone before verification, restore and rollback. It is not a measured rate.

An isolated Docker rehearsal used the production Linux amd64 RustFS 1.0.4
manifest `sha256:ed9210d6411d77ffceb70d94b964a3cb7d225983368bc25bebe01e995293dcc2`.
With synthetic credentials only, create a bucket and four fixtures (large
chunk, metadata, marker, empty object), stop cleanly, mount that volume
read-only in a networkless Linux Python worker and stream into a second
volume as 10001:10001. In the final run all 54 entries matched on source,
readback and source recheck. Restart the pinned server with only volume two
and the same synthetic identity. Listing and GET compared exactly for four
objects totaling 12,583,038 bytes. This exercised neither production identity
recovery nor network throughput, tenant IAM, historical queries or cutover.

### Cold transport and capacity observations (17 December 2026 UTC)

`cold_channel.send_tree` consumes one connected source socket;
`receive_tree` consumes one accepted destination socket. Use fresh, dedicated
run certificates and independent CA-verified TLS contexts with reciprocal
leaf pins. The sender checks the DNS/IP SAN. Both endpoints require TLS 1.3,
no session reuse, a matching role-specific run header and clean TLS shutdown.
Timeouts are per operation, not a bulk deadline. The receiver acknowledges
TLS shutdown before performing its final disk readback. A returned sender
hash does **not** mean acceptance. Compare both receipts independently and
terminate both workers before the retention budget expires. Neither this
library nor a successful local rehearsal grants production access.

Two Linux Python processes (UID/GID 10001, no external network, 512 MiB
container) transferred 7,509 synthetic files in 3,492 directories, including
a chunk larger than 512 MiB. Transfer took 18.9 seconds and the receiver
finished readback at 30.5 seconds. The source recheck matched. These are
loopback numbers, not a measurement of S1 to S5 or the shared HDD.

At 06:52 UTC all 16 visible closed Prometheus blocks appeared in the shipper
journal, latest block end 06:00 UTC. Recheck at drain; this is not S3 parity.
The Prometheus TSDB and proposed destination share `/dev/sdb1`, not two
independent capacity pools. A 15-minute grid over 72 hours ending around
06:50 UTC returned 288 of 289 points for the S1 root filesystem. Among
observed pairs, maximum losses were 0.353 GiB in one hour, 1.793 GiB in
12 hours and 3.376 GiB in 24 hours. Missing points and unmeasured bursts
preclude a hard upper bound. These observations neither override the 120 GiB
floor nor extend the comparison-only exception. Keep production on `source`
until capacity, recovery evidence, throughput and rollback are independently
qualified.

### Cold relocation: authorized destination only

The `prepare` phase only adds the retained destination claim. Never jump phases. Before staging, confirm
`offline` is live, source pods and endpoints are absent, all workers have
exited and the new S5 claim is not mounted. Require matching private tree
receipts, isolated restore and inventory/marker/identity checks, and enough
time to roll back. Verify the source UID and S5 bound PV, claim UID, mount
UUID, device and `Retain` again. The partial S5 candidate is never eligible.

After independent acceptance the operator must place the private restore
receipt at the root of the new S5 claim as `cold-restore.json`, **outside**
`workshop-s3`, regular file 10001:10001 mode 0600, single link, exclusive
creation. Include run identity, source and destination PV/PVC identities,
matching source and readback SHA-256, restore evidence and decision time.
Pin only its SHA-256 in `warmColdRestoreReceiptSHA256` in the same revision
as `stage-s5`. The init container checks that file against Git, not the
truth of its contents. It does not replace independent acceptance or rescan
the entire mutable store on restart. The RustFS process sees only the data
subdirectory. Keep the receipt on the retained PVC for future restarts.

1. `stage-s5`: change only the stopped Deployment's node, claim and init
   guard. Both CronJobs remain suspended. Verify zero replicas and zero
   endpoints, the exact new claim and the unchanged Service, certificate,
   root identity and Recreate strategy. Do not mount the source again.
2. `start-s5`: raise that Deployment to one replica with both schedules
   still suspended. This is a **production write boundary**: the sidecar
   can resume as soon as the endpoint is Ready. Confirm exactly one S5
   endpoint, verified TLS, historical Store and strict query parity, new
   uploads, backlog recovery and healthy TSDB ingestion. If validation
   fails, return to `stage-s5` to fence writes and reconcile all deltas
   before any rollback. Never route back automatically.
3. `serve-s5`: after reviewing missed executions, resume the two schedules.
   Verify the next inventory, natural cascade and hourly archive
   (socrat-3). Keep the compactor fenced. No phase deletes the source.

Helm cannot check the previous revision or attest a real receipt. Protect
all phase changes through Git and targeted reconciliation, not live scaling.
Reverting a Git revision alone is not safe after a target write.

### Cold worker time and traffic budget

Use the same immutable UTC epoch-second `cutoff` for sender and receiver,
including destination readback. Derive it **before drain** from the oldest
unshipped data, verified effective retention, remaining disk, measured
restore and shipping catch-up costs, and rollback margin. Never reset it on
retry. The library rejects windows longer than 36h, not an authorization to
use 36h. Reserve at least 12h of the 48h retention for recovery and shorten
the window further for preexisting backlog and other constraints. Confirm
`storageRetention` in Prometheus runtime info, not only the desired CR.
Do not start if projected transfer and verification cannot fit. A blocked
system call cannot be cancelled by the cooperative window: enforce a separate
worker deadline and monitor completion independently.

`mib_per_second` is a mandatory integer ceiling (1–8 MiB/s), not a minimum
throughput. The source charges every frame with at most one chunk of burst.
Both workers stop accepting results on UTC or monotonic expiry or observer
veto. A 148,489,650,176-byte tree needs over 39h at 1 MiB/s before verification;
the earlier rate-limited shelf backup is not a qualifying throughput test.
This does not change the source disk, independent lease or recovery gates.

### One-time expired compaction input cleanup, 2026-12-18

`expired-inputs-20261218.yaml` is a destructive one-shot Pod outside Argo.
Do not replay it. The operator approved reclaiming S1 history. Use only the
native Thanos cleanup command, not compact, mark, object deletion scripts or
filesystem edits. No root identity, volume mount, retries or change of TTL.
The command acts on current bucket state, not an embedded allowlist, and can
also remove old malformed partials. Recheck the entire inventory immediately
before creation. Require no partials, no competing writer of marks, no active
compactor, no quarantined inputs and exactly the reviewed 94 expired raw
compaction inputs, each covered by an unmarked, non-quarantined successor at
the same resolution, with matching labels, enclosing interval, nonzero samples
and source inclusion. Compare the full surviving key, size and ETag inventory
and actual root free space afterwards. This is not a data migration or proof
of sample parity. Keep the 48h delay, compactor hold and all PVCs intact.

The first process received a TCP refusal on the initial bucket location GET
before listing. A separate inventory verified identical keys, sizes and ETags.
Revision `-b` waits 25 seconds for network initialization before invoking the
single native command. Do not retry an uncertain delete.

### Explicit one-time raw history retirement, 2026-12-18

The operator explicitly requested permanent loss of the 99.2 GiB raw cohort
on S1, without requiring downsampled replacements. This exception is not
scheduled retention or authorization to remove any other cohort. The frozen
set has 381 raw block IDs and 106,527,464,928 object bytes. SHA-256 of sorted
concatenated ASCII ULIDs without separators:
`8a0f70fa2c0b3a81157b6673168abb2c86db5988ce8469edfa37b21dcc829aaa`.
Do not select by time alone. Exclude all later arrivals, all special markers,
all other resolutions and both quarantines. Keep private manifests outside Git.

Require stable complete inventory and unchanged metadata, sizes and ETags for
every target; zero prior deletion marks, no competing compaction or cascade,
healthy ongoing local ingestion and preserved WAL and shipper journal. Use the
pinned one-shot Pod security envelope of the expired-inputs operation with
`tools bucket mark`, the tier marker identity, explicit repeated `--id` and
`--marker=deletion-mark.json`. Validate every marker and every original object
before proceeding. Allow the raw Store to drop marked inputs before physical
cleanup; temporarily shorten only its mark visibility delay, then restore 1h.
For this explicit purge only, use a separate native `tools bucket cleanup`
invocation with a 1s delete delay after verifying the exact expired set and
no partials; do not change the 48h compactor policy. No automated retry.
Verify all non-target objects, shipper and root disk after cleanup. This creates
intentional historical gaps; current local Prometheus overlap is not a backup.

At 11:48:14 UTC the one-shot cleanup reported 381 deletions. The independent
S3 listing contained exactly the 63 expected surviving objects across 12
blocks, unchanged sizes and ETags, no remaining deletion marks. S1 root free
space reached 182,806,528,000 bytes. Target block bounds spanned December 1
00:00 through December 18 10:00 UTC, not every block in that time range.
The local TSDB and three later arrivals were excluded. The Store visibility
override is reverted; the normal 48h compactor policy was never changed.
