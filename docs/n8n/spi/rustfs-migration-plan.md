# RustFS SPI artifact migration — implementation contract

Status: dedicated writer deployed legacy/OFF on 6 November 2026; new-job S3 selection remains OFF. See live acceptance evidence below.

Goal: put bounded, redacted SPI evidence files into private RustFS S3 storage;
GitHub receives narrative and concise permanent authenticated file links, not
large evidence payload comments. Keep existing evidence comments until a separate
verified historical migration. Never silently fall back to comment dumps on S3 failure.

## Baseline and deployment safeguards

- Isolated worktree /tmp/homelab-rustfs-spi, fetched main be3a561.
- Existing n8n workflow identities, credentials and PVC/encryption key stay intact.
  Calendar unchanged, blog WRITE_ENABLED=false. No fake production incidents,
  test Telegram spam, automatic issue closure/repair or resetting queues/leases.
- All four cluster nodes Ready. socrat-0: about10Gi free memory, filesystem592Gi
  free on884Gi NVMe. Other nodes have much less available memory. Candidate:
  standalone RustFS on socrat-0, separate20Gi Retain local-path PVC, CPU/memory
  requests/limits. This is NOT HA or an independent backup; monitor real disk
  usage (local-path requested size is not an enforced filesystem quota).
- Pin a verified official release/image digest; inspect current RustFS support,
  security advisories, resource needs and IAM/health compatibility first.
- Root RustFS credentials only in dedicated precreated Kubernetes Secret. SPI
  receives only narrowly scoped bucket/prefix write/read credentials, never root.
  Download gateway receives read-only credentials. No secrets committed/logged.
- GitOps source via a new Argo application. No external S3 API or console exposure
  by default; protect eventual browser routes with existing Authentik access
  policy, valid TLS, no arbitrary forward headers or unconditional access.
- Foundation may be deployed before publication switch. Keep SPI S3 switch OFF
  until real bucket/credential, upload/download/hash and auth checks pass.

## Artifact contract

- Private bucket spi-evidence; immutable content-addressed prefix
  spi/v1/<64hex event_key>/<64hex manifest_sha256>/.
- Preserve the exact bounded ASCII JSON bytes produced by existing prepare_bundle;
  concat parts in order to reconstruct each artifact and manifest, then verify
  all existing SHA256 values before upload. Truncation/redaction/unreviewed data
  remain explicit. No widening evidence scope or limits as part of storage work.
- Deterministic names manifest.json and E001-<sanitized-name>, etc. Validate keys,
  event/hash/id/name at publisher and gateway. Reject traversal, unsafe encodings,
  unexpected query parameters, redirects and arbitrary upstream URLs.
- Separate index file can list filenames, hashes and permanent download URLs;
  do not introduce a self-referential manifest hash.
- Proposed stable URL origin https://spi-evidence.socrat.alchemmist.xyz. Browser
  access requires Authentik authorization. No expiring presigned issue links,
  public bucket, credentials in URLs or anonymous contents/listing. Serve as
  attachment with correct MIME, nosniff, bounded reads, no browser-executable HTML.
- Use verified S3 SigV4/SDK. If using standard library, add deterministic signing
  test vectors, URI/query/header/UTF8 coverage and redirection safeguards.
- Same deterministic PUT may be reconciled/retried after ambiguous transport;
  existing bytes must match size+hash, never silently overwrite a mismatching key.
  Upload/checkpoint files before GitHub publishes links. Upload/retry never reruns
  model analysis or duplicates the primary GitHub publication. Temporary object
  storage failures should remain durable safe deferred work with backoff.
- Preserve current GitHub publication intent/marker reconciliation and explicit
  WRITE_NEEDS_REVIEW. Lock backend choice per publication; never reinterpret an
  ambiguous old comment intent or silently abandon in-flight legacy artifacts.
- S3 mode: primary narrative + compact file index/links only, no raw artifact
  comment parts. Old mode/jobs remain interpretable. Historical downloading and
  replay remain supported, with hashes checked independently.

## Gates before enabling writes to the new backend

1. Helm render, schema/policy and unit tests pass; source review resolves P0/P1.
2. Consistent SQLite backup verified before rollout; existing jobs preserved.
3. RustFS ready, Retain PV/PVC verified, no public bucket/console/API, no root
   credentials mounted into SPI/gateway. IAM negative tests: denied other prefix,
   reader PUT/delete denied, writer delete/admin denied.
4. Small isolated fixture upload/get/checksum (not an incident); transport retry
   and checksum mismatch tested offline. Gateway auth-negative/TLS/path tests and
   authenticated download produce identical bytes. Human login is not claimed
   without an actual session.
5. Enable only new publication flow; inspect one real queued incident naturally,
   exact primary URL and its file links, no new Telegram messages for testing.
6. Preserve prior files/comments and rollback switch. Record actual commit/revision,
   tests independently run, monitoring, backup/HA limitations and remaining work in
   runbook + LLM-wiki. Recurring backup is not claimed unless deployed and verified.

## Foundation source continuation (not activated)

The disabled foundation source now includes private IAM/Secret/Authentik
provisioning tools, protected read-only artifact gateway with SigV4/hash/security
tests, verified health routes, optional TLS browser routing and explicit rollback.
Read `docs/rustfs/foundation-review.md` for source evidence and
`docs/rustfs/activation-checklist.md` for actual phased runtime gates.
All committed activation switches remain OFF. Independent source review and real
runtime bucket/IAM/SSO/TLS/download tests are still required. No publisher switch
is implemented by this foundation change; foundation must be up and tested first.

## Dedicated SPI writer runtime (source complete; activation gated)

`storage_runtime.py` is called by `service.serve` before Store recovery or dispatch.
`SPI_EVIDENCE_BACKEND=legacy|s3` selects only new unlocked jobs; durable job backend
locks remain authoritative. OFF without `SPI_S3_WRITER_FILE` is unchanged. OFF
with retained credentials loads the S3 client for already-S3-locked jobs. ON
requires `/s3-writer/credentials.json`, an at-most-8192-byte JSON object containing
only `access` and `secret`. Invalid/missing files stop startup, never fall back.
Projected Secret symlinks and root:fsGroup1000 mode0440 are supported; public
read or group write is rejected. No credentials in env, argv, logs or repr.

Offline provisioning: `python3 scripts/rustfs/spi_writer_secret.py --private-dir PRIVATE_DIRECTORY`
reads existing private `storage.json` and `bootstrap-journal.json`; it does not
bootstrap anything or call APIs. It verifies distinct root/reader/writer access
and secret values and exact journal ownership hashes. Only writer credentials
are serialized into `automation/spi-evidence-writer`, key `credentials.json`.
Output is private0600, exclusive-create, idempotent only on exact match; drift
is refused. Never print or commit the output. Separate authorized review/apply
must install only that writer Secret, not root/reader credentials or broader IAM.

Rollout sequence (not executed by this source change):
1. Independent source/security review and live gates first. Keep evidence OFF.
   BEFORE any push, take a fresh consistent SQLite backup using SQLite backup
   API (not a raw copy of a WAL-active database), verify restore/integrity and
   record immutable byte counts/SHA256 checkpoints. SPI is auto-synced on push.
2. Review measured inventory of pending/locked legacy jobs and ambiguous primary
   intents. Legacy-only locked continuations retain their original backend;
   resolve review states without resetting queues, leases or retry budgets.
3. Provision only the writer Secret offline, review its metadata privately, then
   separately authorize apply. Enable only SPI automation/app=spi-triage to
   RustFS namespace/app=rustfs TCP9000 AND-selector peers; no broad RBAC.
4. Before activation, independently prove live RustFS conditional create/race,
   immutable readback byte/SHA, and ambiguity reconciliation semantics. Offline
   tests do NOT claim those live semantics. Observe patient retries and independent
   storage/LLM budgets; allow their bounded retry windows, never force resets.
5. Activate new-job S3 selection only after consistent inventory and gates pass.
   Capture immutable per-artifact and manifest byte/SHA checkpoints before publish.
   Never use a dump fallback or overwrite a conflicting object.
6. Roll back new-job selection with `s3Evidence.enabled=false` and
   `s3Evidence.retainCredentials=true`, retaining Secret mount and exact network
   peers while S3-locked jobs continue. Do not remove credentials until measured
   inventory proves no S3 continuations need them.

Historical comments and the existing downloader remain available. Standalone
Retain storage is not HA, quota enforcement, or an independent backup. Original
workflow/credential IDs, PVC/encryption and calendar/Yandex/blog WRITE_ENABLED=false
are unchanged. Live RustFS conditional semantics were subsequently verified in the OFF acceptance described below.

## Actual legacy/OFF rollout — 6 November 2026

Dedicated `automation/spi-evidence-writer` was rendered with the reviewed offline
helper using the existing private writer/bootstrap ownership journal, then applied
before worker rollout. No root/reader keys were given to SPI. Source was fetched,
rebased and pushed over HTTPS. RustFS alone was manually synced with prune=false;
no root or unrelated application sync was requested. Initial deployment revision
`28daf9a0449c6c5d2a36377e87eead59308996ed` was Synced/Healthy for SPI and RustFS.
The explicit `values-off-live.yaml` overlay preserves disabled chart defaults and
is selected by the tracked SPI Application. RustFS live values enable only the
reviewed `spiWriter` AND-selector TCP9000 ingress.

Fresh private SQLite backup API snapshots preceded both source pushes. First
backup: 23,404,544 bytes, SHA256
`789400aec803dd14645a52261dd3e0b77e2fd81f805cc3349e27fe0c72551a85`.
Second pre-push backup: same byte count, SHA256
`d0b7a8745f69365979032dd4f291c90e84aae66c72b5e67a96a79368ab6e3c98`.
Each reopened successfully, SQLite header valid, integrity_check=ok and no FK
violations. Private snapshots, ID/creation/intent baseline and benign fixture
receipts are retained under the operator's private homelab/spi-off-acceptance
configuration directory; no incident evidence is dumped into this runbook.

Live worker: existing pinned Python base plus ConfigMap source, legacy selection,
0440 `/s3-writer/credentials.json`, successful `load_storage()` dedicated client.
ConfigMap source matches tracked files except Helm's final newline removal.
New isolated benign storage fixtures (not jobs/events) passed PUT/GET/SHA,
exact-repeat and different-byte conflict, and **direct signed conditional PUT
against an already-existing own new fixture returned 412 with unchanged bytes**.
Two direct simultaneous create contenders returned 200 and 412; final bytes
matched the winner. Live PUT with an intentionally lost client response reconciled
by live GET; a separate process/new client verified repeat receipts. This is a
storage-only response-loss seam, not a production job or worker restart claim.
Fixtures remain retained; no historical/public/original45B collision or deletion.

Writer and reader each returned explicit XML AccessDenied 403 for other prefix,
other bucket, list, delete-own-new-fixture and admin; reader PUT was also 403.
Gateway reader GET returned the new fixture's exact hash. Gateway TCP9000 and
Authentik TCP9001 were permitted. Unrelated n8n pod TCP9000 was refused, not allowed;
actual RustFS policy retains exact namespace AND pod peers. Public artifact
without a session returned 401 with verified TLS. Console verified TLS returned
200; existing accepted nativeOIDC/human45B/hash evidence remains accepted, not
re-enacted. Console GetOnly and human IAM were not modified.

After snapshot retained all 289 IDs and creation times, all terminal states and
terminal result receipts, and the original primary intent. Only normal observed
state movement: one processing->retry, one retry->processing. No resets, forced
selection, lease/budget edits, reopening or dead revival. Inventory: 145 effective
legacy-locked jobs (144 artifact-publication receipts plus one primary intent),
all terminal; 112 nonterminal jobs remain new-selection-eligible, and 144 total
jobs are unlocked. Explicit publication_backend fields are absent in this older
inventory. Existing primary intent lacks primary_done, but must remain legacy;
absence of a new explicit field does not make it safe to reinterpret. Turning ON
would select S3 only when those eligible jobs naturally reach backend selection;
it would not migrate those 145 legacy continuations. No ON was performed.

Rollback: keep `s3Evidence.enabled=false`, `retainCredentials=true` and exact
writerSecret in the live overlay. Keep Secret/mount/network access until measured
inventory proves no S3-locked continuations need them; never remove historical
comments/files. RustFS PVC remains Bound with Retain PV. Standalone storage is not
HA or an independent backup. The observed Kubernetes context has four Ready
nodes; no nodes/topology were added, removed or changed (a seven-node claim is not
made). n8n identities/workflows/PVC/encryption, calendar/Yandex/blog WRITE_ENABLED,
NetBird/Mac/VPN/DNS/shared edge and human IAM are outside this deployment change.

## SPI S3 activation — 6 November 2026 (natural publication pending)

Supersedes earlier OFF/not-deployed statements for SPI only. Approved source
`7e1cd0a9ccccdb8322815a1d8b20bdd9060f502b` passed rereview; OFF/live readiness
at `e7a23613ce3e5c62ed1635f27068109991724f2e` passed. Authorized minimal ON
activation is `af9cbcdac8bd03a2ce2b0155b23193e8bad33938`, changing only
`charts/spi-triage/values-off-live.yaml` enabled=true and explanatory comments.
Both SPI and RustFS were Synced/Healthy there; actual worker loaded backend=s3,
S3Evidence, with client SHA256
`97604f85646d55ba1f36c384be4034becc786608a3ee39663a42d8e6b2d72c5c`.
No image rebuild; ConfigMap source is unchanged from accepted OFF deployment.
Fresh SQLite backup API checkpoint before activation: 23,404,544 bytes, SHA256
`fa338ee2369fd5b021f8cc5de0d2f40c2109ed743f69a5862e236c97e0a65acb`;
independent integrity/FK checks passed. A subsequent consistent snapshot passed
those checks too (SHA256
`81a4741781b58c38d81e5a51e505c20d85d35daf7cdc0b15c2fbabd398608a27`).
Private checkpoints remain under ~/.config/homelab/spi-final-acceptance/.

Bounded natural observation 12:39:14–12:42:15Z found **no S3-selected job**.
Queue remained 100 queued, 11 retry, 1 processing, 170 complete, 5 dead,
2 dry_run. No real S3 GitHub narrative/manifest/artifact link can yet be cited;
Reader byte/hash/truncation/missing proof for a real publication is **pending**.
Do not interpret ON/Healthy or prior benign storage fixtures as end-to-end proof.
No forced claim/reselection, lease/budget reset, dead revival, synthetic alert,
model call, GitHub test write or Telegram replay was used.

289/289 original IDs/creation timestamps survive. All 177 original terminal
states/results/intents are unchanged; one complete row naturally gained a
redelivery timestamp/count. All 145 original effective legacy locks retain their
results/intents (144 rows wholly unchanged). Legacy-only original continuation
markers must remain as-is; they are not migrated by ON. Independent Telegram
outbox remains 73 rows: 66 applied, 7 pending; URL/event/revision/state and
acknowledgement unchanged, two pending rows advanced ordinary retry timing/count.
393 Telegram receipts and 212 receipt events are byte-for-byte row-equivalent;
no replay or outage injection. Exact-primary semantics are independent of S3.

Tests: prior source rereview 151 SPI + 5 chart/helper + 29 RustFS passed;
activation reran 5 chart/helper tests and both chart lints successfully. Prior
OFF actual conditional 412/race/ambiguity/IAM denial gates remain accepted.
Existing nativeOIDC human/download45B hash evidence remains accepted, not
re-enacted; console GetOnly unchanged. No new human logout/outsider claim.
A real-publication anonymous/forged-auth read and scoped Reader verification
must still be recorded when a natural eligible job actually publishes.

Backend-preserving rollback: set only enabled=false in the same live overlay;
retain retainCredentials=true, dedicated writer Secret/mount and exact network
grants while any S3-locked continuation exists. Fetch/rebase before scoped HTTPS
push; never erase historical comments/files or reset job state. Standalone Retain
storage is not HA, enforced quota or independent backup. Four Ready nodes were
observed in the existing context, not seven; no topology change or seven-node
verification is claimed. No n8n identities/workflows/credentials/PVC/encryption,
calendar/Yandex/blog WRITE_ENABLED, NetBird/Mac/VPN/DNS/shared edge, human IAM or
RBAC changes were made by activation. Final acceptance report:
`/tmp/spi-s3-final-live-acceptance.md` (PENDING until real publication proof).

## Private graph checkpoint identity (staged, not deployed)

[Issue #1059](https://github.com/alchemmist/homelab/issues/1059) separates
[private graph working state](../../../services/spi/docs/alert-graphs.md#private-checkpoint-format-staged-not-enabled)
from evidence. Only `spi-checkpoints` receives `s3:GetObject` and `s3:PutObject`
on `arn:aws:s3:::spi-evidence/spi-checkpoints/v1/*`. No bucket listing,
delete, admin or evidence grant. Do not extend the gateway, console, evidence
writer or Authentik mappings. This is a separate machine identity, not a group.

Use the reviewed [foundation mc binary and private inventory](../../rustfs/live-foundation-20261105.md#machine-results-actual-live-not-mocks).
From the repository root, plan without requests or local credential generation:

```sh
python3 -m scripts.rustfs.checkpoint_identity --credentials "$PRIVATE/storage.json" \
  --mc "$ABSOLUTE_MC" --mc-sha256 "$REVIEWED_SHA256"
```

Only after separate operational approval, verify the existing private foundation
and ownership journal, exclusive IAM change window and trusted Socrat RustFS
port-forward on loopback `127.0.0.1:19000`. Do not trust an existing listener.
Keep the directory outside Git at 0700, files 0600. Append `--apply` only for
this dedicated command. Do not rerun the foundation bootstrap. The first run
creates `checkpoint-credentials.json` and `checkpoint-journal.json` before
creating the scoped policy, user and binding. A subsequent journaled run only
verifies state. If interrupted or mismatched, stop and inspect privately; do
not reset the journal, adopt, rotate or blindly repeat mutations. Preserve both
files off-node. Never copy `storage.json` to SPI.

The local RustFS 1.0.4 fixture used synthetic identities, disposable storage
and the pinned mc client. Missing checkpoint GET returned 404, conditional
PUT returned 200 then 412, original bytes survived, and capture/PNG retries
and timestamp conflicts behaved as expected. Reader and writer GET/PUT of
checkpoints, checkpoint GET/PUT of evidence, bucket listing and checkpoint
DELETE each returned 403 AccessDenied. These are isolated results, not live
acceptance. Before worker activation, review transport confidentiality, verify
actual grants and denial boundaries, and deliver only the new machine credentials
through a separately reviewed Secret. No checkpoint is published or copied by
this IAM command. Roll back by keeping the worker on the retained PVC; preserve
all objects and identities pending explicit revocation review.
