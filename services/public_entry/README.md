# Closed TLS refresh boundary

`tls_refresh.refresh()` takes an independently approved map of `(namespace,
Secret name)` to exact DNS SANs, a named-read callback and a timezone-aware
clock value. It performs no Kubernetes transport or listener configuration on
its own. Never build its input from unreviewed Ingress requests. There is no
list/watch, retry loop, last-good key fallback, RBAC manifest or deployment.

- An ambiguous source is not fetched. Each remaining reviewed reference is
  passed to the callback once. A successful reply must be a matching v1 TLS
  Secret, not terminating, with bounded base64-encoded certificate and key.
  Only those two fields are decoded. The transport must independently cap
  total response bytes, deadlines, request destinations and redirects.
- A completed scan omits denied, missing, transiently unavailable, or invalid
  sources. Use the **same result** for material and host eligibility; do not
  re-fetch a key after checking it. Keep the result in memory; it contains key
  bytes and is not a report to serialize, log, or publish outside the local
  trusted consumer. Omission withdraws all associated aliases and may sacrifice
  availability during transient failures. Fixed reason strings do not contain
  server response content.
- An interrupted scan, a stopped publisher or a broken connection to Traefik
  does not constitute consumer withdrawal. The caller still needs atomic
  application, a nonempty strict-SNI withdrawal config, bounded staleness and
  listener-side acceptance. This is not proof of public certificate trust,
  application authorization, route parity or isolated survivor availability.

A local rehearsal used the pinned Traefik in an isolated network namespace
with a loopback marker and only disposable fixture material in tmpfs. Three
sources covered four names. Fresh connections checked leaf fingerprints and
HTTP markers on admitted names and strict SNI rejection on withdrawn names:
initial 4/4 serving; synthetic 403 plus 503 left only the unrelated source;
clearing only the 503 restored that source, not the denied source or its alias;
all missing withdrew all four; restoring the fixture restored all four. No
cluster credentials, public listener or real Schoolbot key were involved.

`tls_witness.observe()` is an operator-side, loopback-only measurement, not
part of the key reader. Supply the **complete independently reviewed host set**
(including removed aliases) and the currently expected admitted fingerprints.
Only `trusted-match` counts as applied and only `strict-rejection` as strict
withdrawal. An untrusted fallback leaf, a different but trusted leaf, a TLS
error, or a stopped socket never acknowledges withdrawal. Each observation
uses new TCP and TLS, checks SNI and trust, and sends no HTTP request. One
sequential sample does not bound the stale interval, prove all workers agree,
or enforce a fence after the observer or publisher fails.

Read-only Moscow baseline: through a loopback port-forward to the existing
blog-only controller, both blog aliases matched trusted public leaves sampled
at the HOME IP immediately beforehand. The real Schoolbot SNI and a synthetic
unassigned SNI each gave an untrusted certificate, **not** a strict rejection.
The public samples were comparison fingerprints, not authorization to fetch
those keys. The legacy controller was not changed; this is not a successful
withdrawal or a real-key Schoolbot test of the proposed common replica.

Default witness trust uses system CA roots and hostname verification. The
expected leaf fingerprint is an additional equality check, never a substitute
for certificate trust. A different trusted leaf is not an acknowledgment.

`tls_issued_refresh.issued_refresh()` composes a separate caller-supplied
writer approval (exact source, certificate UID and alias set), an independently
validated issuance witness and one exact TLS Secret GET. No approval is created
by the library. An unapproved source, invalid/ambiguous ownership or missing
initial issuance never triggers that key read. The leaf in the selected bytes
must equal the issued fingerprint, and the Certificate and CertificateRequest
UIDs/opaque versions must still match on the second observation. Failure omits
the source and all its aliases; other independently valid sources can survive.
This returns an in-memory batch, not persistent revocation, a freshness lease,
a global cross-source transaction, or a listener acknowledgment. A runtime
would still need bounded reads, an independently trusted approval source and
consumer-visible fencing. No production grant or runtime wiring is included.

`route_install.RouteInstaller` is a local, single-writer staging rehearsal on a
trusted private parent directory. It creates a new dedicated directory, runs
this checkout's route compiler and atomically replaces `routes.yaml`. Withdraw
one owner by staging the explicit remaining nonempty set. No caller-supplied
route bytes, empty-set withdrawal, restart adoption, shared directory, keys,
cluster writes or provider acknowledgement. If directory fsync fails after
rename, the new file may already be visible: do not infer rollback. This does
not change the projected ConfigMap in the disposable runtime chart.

After writer process loss, do not clean or adopt the old directory. A process
exit just before rename can leave the prior complete `routes.yaml` and an
unpublished `.candidate-*`; just after rename the new snapshot can already be
visible. A new writer can rebuild the intended owner set in a different fresh
directory without touching either outcome. No consumer is switched to it.
These process-exit observations are not power-loss durability guarantees.

Run the staging library from a complete trusted homelab checkout, not a copied
package or wheel: the compiler resolves its chart and catalog from that same
checkout. Relative staging paths bind to the caller's working directory when
the writer is created and do not follow later working-directory changes.
The parent must remain under exclusive trusted control: mkdir and the first
identity observation are separate operations. The later device/inode check
can reject a different opened directory, not prove the absence of an intervening
rename. This is not a shared-directory writer or a security boundary against a
process that can replace the parent or its entries.

### Withdrawal observed at the listener (3 December 2026)

A disposable internal container network ran the cached Traefik image
(`7dba2e86053d` local image ID), two distinct HTTP marker backends and a
client verifying the fixture certificate and each real SNI. No production
keys, listener, webhook or published host port. The same listener stayed up
through each individual trial. Generated route bytes came from `RouteInstaller`.

| Provider layout | Fresh HTTPS GET after withdrawing PR Agent |
| --- | --- |
| Host bind mount; nested `routes/routes.yaml` under watched root | Still PR Agent 200 after 40 s; blog 200. |
| Linux named volume; same nested layout, atomic in-volume rename | Still PR Agent 200 after 40 s; blog 200. |
| Linux named volume; atomic rename directly to watched root `routes.yaml` | PR Agent 404 and blog marker 200 after 0.7 s; both distinct markers 200 again after restoration (1.8 s). |

These are sampled outcomes, not a reload deadline. Being loaded on startup is
not evidence that nested replacements are watched. The successful fixture
copied the complete staged bytes to a temporary file on the destination volume
and renamed it there; it did **not** make the staging directory a shared TLS
writer. Before considering a different runtime or projected ConfigMap layout,
require verified HTTPS withdrawal **and** a surviving neighbor on that layout.

In a subsequent isolated k3s v1.36.5 trial, the rendered `file-runtime`
Deployment used its actual two-ConfigMap projected `/dynamic` volume and
separate disposable certificate mount. Only the placement selector was adapted
to the single lab node. Synthetic PR Agent and blog marker Services used the
compiled backend names; no production API, webhook, credentials or ports.
Two initial attempts lacked a valid HTTP baseline: the lab API was bound only
to loopback and CoreDNS was not ready. They are not withdrawal evidence.
After restoring lab API reachability and waiting for CoreDNS readiness, fresh
verified HTTPS requests through a loopback port-forward observed both markers
(200), then PR Agent 404 with blog still 200 **80.1 s** after the ConfigMap
update, then both original markers 200 **79.9 s** after restoring the route set.
The runtime Pod UID and restart count stayed unchanged. This measures end-to-end
sampled convergence, not a kubelet projection SLA or immediate revocation. A
successful API write does not complete rollback. All three fixture namespaces
were removed and the lab VM stopped. No public entrance was switched.
For an already obtained **local disposable** Traefik v3.7.19 `/api/rawdata`
JSON sample, run `python -m ci.quality.local_route_provider blog monori`
(or `blog` after withdrawal) with the sample on stdin. The command performs no
network operations and prints only a verdict. It checks the expected file
router/service identities, matchers, priorities, TLS settings and backend URLs;
it neither authenticates the sample nor proves backend health, continuous
availability, certificate selection or adoption by a cluster controller.
