# Thanos 5m drill: staging, NOT active production storage

Production on node 1 still reads/writes `/var/lib/socrat-thanos-5m`. Neither
raw storage on 0 nor 1h storage on 3 is being migrated. `thanos-5m-s1-candidate`
is RWX, Retain, NFS served by 0: three distinct existing roles need simultaneous
access; this is not three replicas of one writer. Requested 16 GiB is not a
hard quota. The pilot did not demonstrate loss of 0 or crash safety.

A source-read-only online seed of the completed block is in `warm-only/`.
Source/target stream checksums matched for 10 files, 3,986,362,815 bytes. An
earlier 96 MiB copy helper was OOMKilled; its incomplete tree is isolated in
`aborted-preseed/`. Neither tree is a production bucket root or a cold backup.
Retry used periodic flush/fsync, bounded throughput and a 384 MiB cap.

Production acceptance reference: instant query `sum(count_over_time(up[1h]))`
at Unix second `1792785600`, max_source_resolution `5m`, partial_response=false,
`storeMatch[]={__address__="thanos-store-5m.cattle-monitoring-system.svc.cluster.local:10901"}`
returned exactly 900, no warnings. Unknown-store and raw-only controls returned
empty. A loopback-only Store+Query pair on node 0, same Store image digest,
no Service, credentials, or production labels, mounted only `warm-only` via
the candidate read-only and independently returned 900 (raw-only empty).
This is a data read proof, not proof that the live roles have migrated.

## Gates before cutover

* Suspend the hourly `thanos-cascade` via its owner. Let any existing Job
  finish; verify the raw compactor is restored. Do not execute a synthetic
  cascade: it uploads blocks and marks data for deletion on multiple tiers.
* Quiesce both 5m writers: HTTP shelf (upload, finalize, mark) and 5m
  compactor (compaction/marker processing). Store Gateway reads blocks but
  currently has a writable mount; exclude it from the cold copy window too.
  Preserve hidden/staging files and markers; never treat matching metadata
  or the query alone as a full copy. Retain original; verified cold restore,
  complete path/size/hash reconciliation, unmount helpers before restart.
* Move only 5m roles to shared storage. Preserve current paths, priorities,
  singletons and consistency/deletion delays. Query, raw and 1h stay online.
  Do not expose the parent of the staged trees as the bucket.
* Correct the pressure-deletion input: `cascade.py::disk_free_bytes` currently
  samples **socrat-1 /** for the 40 GiB floor. It must measure the actual NFS
  backing filesystem (verified on 0: `/srv/k8s-nfs` on root ext4) before the
  cascade resumes. Check the pressure query on live Prometheus. `thanos-disk`
  measures the old host directory; don't report it as the new shelf or double
  count the retained copy. Validate target size reporting and dashboards.
* Check `/-/ready`, discovery, historical query plus negative controls, then
  compactor status and next naturally scheduled cascade. A successful idle
  run is not an inbound block upload. No blind rollback after new writes.

## Sealed 5m backup replication, December 17

`archive-v1.yaml` is a one-use, manually created archive receiver, not an
Argo source or a migration of the workshop or NFS shelf. Use `create` only
in Socrat, after verifying the names are unused and `local-hdd` is Retain.
Verify PVC/PV binding, node, UID, UUID, device 2065 and an empty volume before
sending anything. The Pod itself opens no listener. Use a single ephemeral
mutually authenticated transfer directly from the S1 host, pinned to the
existing November tar and inventory hashes. Limit payload rate to 1 MiB/s.
Require private exclusive staging and full destination SHA-256 readback of
both files and every tar member against the inventory, without extraction.
Keep interrupted transfers separate and unaccepted. Do not mount production
PVCs, publish into Store, remove either original or reuse the warm candidate.
After verification remove only the temporary Pod and NetworkPolicy by UID;
keep the recovery PVC. This copy does not satisfy the warm migration gates.

## S1 duplicate retirement, December 18

The operator authorized releasing metrics space on S1 after the sealed copy.
The original copy procedure above still cannot remove data. As a separate
step, use `readback-v1.yaml` once against the retained S5 recovery claim,
verify its PV identity and HDD UUID and require successful re-hashing of both
files against the pinned source hashes and the prior member verification
receipt. Recheck S1 hostname, directory and regular file identities, ownership,
sizes, link counts and both hashes with stable timestamps. Only the matching
3,986,391,040-byte S1 `state.tar` duplicate may be unlinked; keep the local
inventory, the full retained S5 archive, the NFS shelf and every active block.
Never treat this as permission to remove any other archive or PVC.

### Separate inactive 5m trees on S1

The opening section above describes the historical drill, not current placement.
On December 18 the three running shelf roles use `active` on NFS, not the old
host tree. Check the actual Store mount and ULID, all Pod volume references,
S1 device, S5 readback, and all three controllers before retirement. Preserve
NFS and the S5 retained archive. The operator approved reclaiming S1 metrics.

Only inactive duplicates of `01M6Z6FB66G4QN1JA5YGWDQBV1` in the legacy
`/var/lib/socrat-thanos-5m` and isolated `seed-five-d616060a-86fd-4834-b892-caac18bd3eda/tree`
are eligible. The seed inspection Pod has no deletion command, token, RustFS
mount or root access. Never mount the PVC root or the live bucket for cleanup.
Require exact path sets, stable device, inode, ownership, permissions, timestamps,
regular single-link files, and pinned inventory SHA-256 for all ten payloads.
Reject extra files, links, marker changes and any hash mismatch before unlinking
only allowlisted files. Leave both mount roots, seed manifest and S1 inventory.
Do not revert shelf placement to local without separately restoring and checking
current NFS history. This does not retire any live RustFS object or PVC.
