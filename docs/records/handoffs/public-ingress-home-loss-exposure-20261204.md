# Direct backend exposure to HOME loss — 4 December 2026, 13:27 UTC

This counts all Ingress paths, including HTTP-01 bridges; it is not an application-only count. Of 45 distinct Service port references, 45 had ready endpoints and 37 had endpoints on only one node. For 33/36 hosts no referenced port had a ready endpoint on either VPS. These counts are not directly comparable to the December 3 app-route inventory.

Read-only sequential snapshot of class `traefik` routes for the 36 managed names. Each Service port is joined to a matching TCP EndpointSlice port and Service owner UID; only ready, non-terminating endpoints with nodeName count. Remaining endpoints mean only placement on socrat-2 or socrat-4, not that any backend, data or entrance survived. No outage was induced.

| Host | Direct Service ports with an endpoint outside HOME / total |
|---|---:|
| `0.socrat.alchemmist.xyz` | 0/2 |
| `1.socrat.alchemmist.xyz` | 0/2 |
| `alchemmist.xyz` | 0/2 |
| `argocd.socrat.alchemmist.xyz` | 0/2 |
| `auth.socrat.alchemmist.xyz` | 1/5 |
| `bot.socrat.alchemmist.xyz` | 0/2 |
| `cats.alchemmist.xyz` | 0/2 |
| `chat.alchemmist.xyz` | 0/2 |
| `fq.alchemmist.xyz` | 0/2 |
| `grafana-mcp.socrat.alchemmist.xyz` | 0/2 |
| `grafana.socrat.alchemmist.xyz` | 0/2 |
| `harbor.socrat.alchemmist.xyz` | 0/3 |
| `img.alchemmist.xyz` | 0/2 |
| `kuma.socrat.alchemmist.xyz` | 1/2 |
| `litellm.socrat.alchemmist.xyz` | 0/2 |
| `llm.alchemmist.xyz` | 0/3 |
| `llm.socrat.alchemmist.xyz` | 0/2 |
| `lms.alchemmist.xyz` | 0/2 |
| `monori.alchemmist.xyz` | 0/2 |
| `n8n.socrat.alchemmist.xyz` | 0/2 |
| `netbird.socrat.alchemmist.xyz` | 0/4 |
| `openhands.socrat.alchemmist.xyz` | 0/2 |
| `pr-agent.socrat.alchemmist.xyz` | 0/2 |
| `rancher.socrat.alchemmist.xyz` | 0/2 |
| `remark42.alchemmist.xyz` | 0/2 |
| `rustfs.socrat.alchemmist.xyz` | 0/6 |
| `search.socrat.alchemmist.xyz` | 0/2 |
| `socrat.alchemmist.xyz` | 0/4 |
| `spi-evidence.socrat.alchemmist.xyz` | 0/2 |
| `spi.socrat.alchemmist.xyz` | 0/2 |
| `status.alchemmist.xyz` | 1/2 |
| `umami.alchemmist.xyz` | 0/2 |
| `venice.socrat.alchemmist.xyz` | 0/2 |
| `wiki.socrat.alchemmist.xyz` | 0/2 |
| `wishlist.alchemmist.xyz` | 0/2 |
| `www.alchemmist.xyz` | 0/2 |

A zero numerator means loss of all current direct endpoints for that host if HOME disappears, before any rescheduling. Nonzero rows may still depend on HOME for storage, authentication, upstreams or control-plane recovery. Two of three etcd voters are at HOME: do not infer continued scheduling after that loss. Physical failure and recovery remain untested.

### Control-plane dependency checked separately

All six Nodes reported Ready in the read-only follow-up. Only socrat-0, -1
and -5 had control-plane roles; the current etcd roles were on -0, -1 and
-2. The default/kubernetes EndpointSlice advertised four ready addresses:
10.250.0.1 and 192.168.0.23 (socrat-0), 10.250.0.3 (socrat-1), and
10.250.0.41 (socrat-5). Four addresses do not represent four independent
hosts; none is a VPS address. NL did have TCP listeners on 6443, 2379 and
2380, but its documented role is etcd-only plus agent. A listening port is
not an independent API server, and its single vote cannot form a quorum.

Do not inject complete HOME loss expecting rescheduling to save the workloads.
Before such an exercise require both a verified outside-HOME write quorum and
an authenticated outside-HOME API path independent of HOME, in addition to
backend/data placement and tested restores. These are prerequisites for
cluster reconciliation, not proof that every already-running data path stops
on loss of quorum. No etcd membership or endpoint was changed.

### Persistent storage failure domains (read-only cluster-wide snapshot)

Of 80 PersistentVolumes, 74 were Bound and six Released. Among Bound PVs:

| Current serving dependency | Bound PVs |
|---|---:|
| HOME local or hostPath, hostname affinity socrat-0 / -1 / -3 / -5 | 15 / 11 / 3 / 29 |
| NFS exported at 192.168.0.23 (socrat-0) | 15 |
| NL local, hostname affinity socrat-2 | 1 |
| Moscow local | 0 |

Thus **73 of 74 bound volumes** rely directly on a HOME node or its NFS
export. Moving a Pod off-site does not make an NFS export independent of
its server, nor can a scheduler move a node-local disk. This is a count of
volume objects across all namespaces, not datasets or the 36 public apps.
It does not inspect contents, rule out application replication or off-site
backups, or prove that any backup can be restored. Released volumes were
excluded, not pruned: release is not evidence that the data is disposable.
Before a site-loss exercise, demonstrate an outside-HOME restore or a
verified independent replica for each required stateful dependency.

### n8n: do not restore the retired SQLite database as current production

On 4 December the live automation/n8n deployment selected `postgresdb` and
`pg-common-rw.postgres.svc.cluster.local`. The n8n SQLite backup CronJob is
suspended by design (`charts/n8n/templates/backup.yaml`); its last successful
run was 21 November. The [November SQLite restore](backup-coverage-20261116.md)
remains valid for that earlier source only. Re-enabling the old job would give
a misleading green backup, not current workflow state. At the December sample
pg-common reported two ready instances, and there were no CNPG ScheduledBackup
objects cluster-wide. That is not an exhaustive audit of off-cluster backups.
Require a current PostgreSQL recovery point, independently preserved n8n key
and file state, and an isolated restore with outbound execution disabled.
No database, credentials, workflow or backup archive was read or replayed.

### First outside-HOME content restoration: the three required LiteLLM branding assets

On socrat-4, fetched only the public light/dark SVGs and PNG icon from the
GitHub raw tree pinned at `a74987161` into a temporary directory. Served the
restored files on an ephemeral loopback HTTP listener, read every byte and
compared SHA-256 with the independent local checkout and trusted HTTPS GETs
of the current production `/branding/` paths through the fixed HOME address.
All three matched: 2,566,162 bytes per SVG, 2,202,042 bytes for the icon.
These are exactly the three files checked by the branding Deployment. The
listener closed and the temporary directory was removed. No production PVC,
Ingress, VPN, application database or secret was used to reconstruct content.
This verifies recovery of the required static files from off-site Git, not
LiteLLM runtime, database, full PVC, public failover, or a physical outage.

The PostgreSQL runbook explicitly records no independent recurring backup
or PITR for pg-common. Bounded named systemd timer checks on 0, 1, 2 and 4
found no PostgreSQL backup timer; this does not exclude other schedulers.
No production n8n data or encryption key was copied to either VPS.

Follow-up: checked named systemd timers on socrat-3 and socrat-5 as well;
only dpkg database backup matched there. The VolumeSnapshotClass API is not
served. CNPG pg-common reports two ready instances, no first recoverability
point and no last successful backup. This bounds the search but cannot rule
out independent external scheduling. Current n8n and n8n-worker Deployment
specs both mount `emptyDir` at `/home/node/.n8n`, with no PVC volumes; the
main deployment obtains N8N_ENCRYPTION_KEY by secretKeyRef (no values read).
Do not treat the November non-database PVC as an authoritative live mount or
export all Kubernetes Secrets. A database-only restore would still lack the
required matching key. Record an independent encryption/escrow destination
and restoration access before transferring any real credential-bearing dump.

### Encrypted transport and retrieval rehearsal (synthetic only)

`bash ci/rehearsal/offsite-encrypted-fixture.sh` generated 64 KiB of random
bytes and a disposable recipient on the operator workstation. Only the CMS
AES-256-GCM ciphertext was placed on socrat-4 (private directory, mode 0600).
After deleting the source bytes and local ciphertext, retrieved the remote
object, decrypted on the workstation, and matched SHA-256. A changed ciphertext
byte failed authentication. Verified remote scratch removal; deleted the
fixture private key. No database or application configuration was exported.
This tests transport and retrieval, **not** durability of /var/tmp, independent
key escrow, a PostgreSQL restore or a production backup policy. The live n8n
main selects S3 binary mode; the running RustFS data Pod was on socrat-0.
Do not treat that HOME endpoint as an off-site attachment backup.

Synthetic logical recovery follow-up (`ci/rehearsal/offsite-postgres-fixture.sh`):
created an isolated Unix-socket-only PostgreSQL 16.16 database locally with
an identity column and a reference to a synthetic attachment. Bundled the
custom-format dump, attachment and random application-key bytes; only encrypted
CMS went to Moscow. Removed the original cluster, dump and local ciphertext,
retrieved the remote object, authenticated/decrypted it and verified the archive
hash. In a newly initialized cluster, single-transaction pg_restore succeeded;
restored row matched the attachment checksum, key bytes matched, and a fresh
insert obtained identity 2. Both temporary locations were removed. The live
CNPG image is PostgreSQL 18.7, not 16.16. This validates the fixture packaging
and logical restore path, not production permissions, cross-store consistency,
n8n credential decryption, independent key escrow, durable retention or RPO.

[18.7 synthetic recovery 47368229447](https://github.com/alchemmist/homelab/actions/runs/47368229447):
three separate disposable runners generated a recipient, produced a custom
dump and restored it, respectively. Both databases used the exact deployed
CNPG image digest and asserted server_version_num 180007; neither had a
network interface for database clients. The source job downloaded only the
public cert. After that job ended, the restore job recovered the fixture in a
fresh cluster, verified attachment and application-key digests against the
restored row, and verified the next identity value. The disposable recipient
and ciphertext shared a CI artifact trust domain: this demonstrates recovery
without the source machine, **not** confidential production escrow. Deleted
the three test artifacts after verification. No production data was involved.

Capacity preflight, not destination approval: a read-only pg_database_size
query on the current pg-common primary reported 111,449,791 bytes for n8n
(no rows exported). The Moscow operator home was on the root ext4 filesystem
with 51,628,367,872 bytes available. Database size is neither pg_dump size nor
RustFS object size. Do not select retention or fill a VPN worker's root disk
based on this comparison. For the first real encrypted backup require a named
durable target with capacity limits and an independently recoverable public
encryption recipient; no private key should be sent to chat or to the target.
