# VPN workload and retained runtime configurations

The chart runs the primary VPN configuration in one Kubernetes Deployment, Helm release and namespace named `x-ui` on `socrat-2`. The former `compatibility` container is disabled; its database and runtime are retained only for emergency rollback.

| Container | Application version | Active database directory | Runtime assets |
| --- | --- | --- | --- |
| `primary` | 3.11.0, runtime verified 3 December 2026 UTC; pinned image digest | `/srv/x-ui-lab/db` | Container image |

The deployment uses `hostNetwork`, `dnsPolicy: Default`, a single replica, and `Recreate`. The primary container uses the `/srv/x-ui-lab` database and runtime. Its database directory must already exist, and its panel and Trojan listeners are checked at startup. The former compatibility database is not mounted by the normal workload.

## Preserved endpoints

Primary listeners:

- Panel: TCP `18082`.
- Subscriptions: TCP `12096`.
- VLESS: TCP `32053`, `32083`, `32063`, `32084`.
- WireGuard: UDP `32085`.
- AmneziaWG: UDP `32086`.
- Trojan backend: TCP `32087`.

Retained legacy listeners (inactive in the normal workload):

- Panel: `172.18.0.1:16582`.
- Subscriptions: `172.18.0.1:2096`.
- VLESS: TCP `2053`, `2083`, `25763`, `48702`.
- WireGuard: UDP `51822`.
- AmneziaWG: UDP `51821`.
- Trojan backend: `172.18.0.1:10443`.

`traefik-edge` owns public TCP `80`/`443` and UDP `443` on `socrat-2`. Kubernetes Ingress routes preserve the existing hostname, panel fallback, subscription prefixes, and exact Trojan WebSocket path. Public Trojan remains on `vpn.alchemmist.xyz:443`. The former `caddy-edge` Helm release and chart have been removed; host Caddy is not used.

The legacy loopback address and dormant native fallback are retained by `vpn-legacy-loopback.service` and the VPN failover role for rollback. They are not part of the normal Kubernetes workload.

## Deployment

From `ansible/`:

```bash
ansible-playbook playbooks/vpn.yml --ask-become-pass
```

This prepares the loopback address on `socrat-2`, verifies that the existing databases are present, deploys the unified release through `socrat-0`, and disables the native VPN and idle host Docker services after successful rollout. It refuses to compete with an active native service or emergency container. It does not perform an initial live cutover automatically.

The release is also included in `playbooks/apps.yml`. The primary runtime is enabled in `charts/x-ui/values.yaml`; the disabled compatibility definition remains available to native recovery. Avoid changing pinned image versions during recovery. Existing installations with `x-ui-lab` or `x-ui-legacy` must use the dedicated migration first; normal deployment refuses to compete with them.

## Consolidating the former releases

From `ansible/`:

```bash
ansible-playbook playbooks/vpn-consolidate.yml --ask-become-pass
```

This playbook pauses the watchdog, waits for its running check under the serialization lock, creates a maintenance inhibit marker, and checks the recovery latch again. It creates private SQLite backups and captures configuration and subscriptions before stopping either old workload. It stages the unified Helm release with zero replicas, waits for the old database writers to terminate, and starts the two-container workload.

Verification compares both databases and all subscriptions, checks listeners and TLS routing, and runs an authenticated public VPN tunnel probe before and after migration. The 2026-10-15 migration verified all 31 subscriptions and 155 normalized links unchanged; authenticated public Trojan-over-WebSocket/TLS requests returned HTTPS 200 before and after the switch. The resulting pod has both containers Ready. Backups are stored privately on the VPS at `/var/backups/homelab-vpn/consolidation-PMDzeic1`. Existing randomized Reality `sid` values and mutable traffic counters are handled by the verifier without ignoring client credentials or configured endpoints.

If cutover or verification fails, recovery stops the new database writers before restoring the old deployment replica counts. It does not restore database snapshots over live data. Monitoring resumes when the migration block exits. After successful verification, the playbook removes the obsolete Helm releases and namespaces `x-ui-lab` and `x-ui-legacy`; host data directories and native fallback services remain intact.

The playbook also applies the Rancher infrastructure classification below. Both former namespaces and Helm releases were removed after verification. The watchdog resumed in Kubernetes mode with healthy VPN and zero failures. All 101 repository tests passed, including rendered Helm and migration snapshot tests.

## Rancher infrastructure namespaces

`traefik-edge` is the public VPN ingress controller. `storage` provides shared storage infrastructure. Both remain installed in their existing namespaces and receive the annotation `management.cattle.io/system-namespace=true`, so Rancher excludes them from **Only User Namespaces**. This classification does not move workloads, change project membership or modify RBAC.

To apply the classification separately, run:

```bash
ansible-playbook playbooks/rancher-namespaces.yml
```

## Automatic VPS recovery

The optional [native VPN recovery watchdog](vpn-failover.md) prepares an independent systemd fallback for both live VPN configurations and Caddy. It fences Kubernetes locally before starting native database writers and requires explicit failback. Use its dedicated playbook to install it.

## Emergency runtime state

- `x-ui.service`: stopped and disabled.
- `x-ui-lab-emergency`: stopped; Docker restart policy `no`.
- Host Docker service/socket and standalone containerd: stopped/disabled when no other Docker containers are running.
- The original service files, container, application data, and runtime assets are retained for rollback.

## Historical initial cutover and rollback

The following records the original separate-workload cutover. For the unified workload, use [native recovery and explicit failback](vpn-failover.md); stopping its Pod stops both VPN configurations.

Before stopping a working runtime, take consistent SQLite backups using the SQLite backup API, verify `PRAGMA integrity_check`, record the client/configuration tables, and check the current subscription endpoints. Keep these artifacts root-only: databases and subscription responses contain credentials.

The October 14, 2026 cutover backup is stored on `socrat-2` under `/var/backups/homelab-vpn/20261014T144504Z`. Verification artifacts are under `/var/lib/homelab-vpn-cutover`.

For a rollback, first scale the affected Kubernetes deployment to zero and wait for its pod to terminate. Only then start its previous runtime:

- Primary: start host Docker if needed, then `docker start x-ui-lab-emergency`.
- Legacy: `systemctl start x-ui.service`.

Do not run the previous and replacement writers concurrently against the same SQLite database or ports. The rollback runtimes use the same live database directories, so restoring a database snapshot is unnecessary unless the database itself is damaged. Restoring a snapshot discards changes made after that snapshot and requires a separate decision.

## Verification

Check that the unified Pod is Ready with both containers running, retaining their pinned images and without unexpected restarts. Verify all original TCP/UDP listeners and the public subscription endpoint. Compare the client records, inbound configuration, keys, users, and panel settings with the pre-cutover snapshots, excluding traffic counters.

3x-ui selects a Reality `shortId` from the configured accepted set when generating subscriptions, so raw subscription bytes can differ between two consecutive requests. Validate that the accepted server-side `shortIds` are unchanged; compare generated links after excluding only that randomized field. Do not ignore credential, endpoint, transport, or port differences.

The cutover was checked against 15 primary and 16 legacy subscriptions, unchanged configuration tables, and an actual Trojan client request through public TLS and Caddy to an HTTPS destination.

Node-local CRI logs may be needed for diagnosis: during this work the control-plane proxy to `socrat-2:10250` returned HTTP 502 for `kubectl logs`. Pod status, readiness, direct listeners, and data-plane checks remained available. This is a separate management-connectivity issue.

## Traefik VPS ingress migration

This section records the 2026-10-14 migration, before workload consolidation. References to two VPN pods describe that historical state.

Applied on 2026-10-14. `charts/traefik-edge` runs a separate host-network Traefik controller on `socrat-2`, with `dnsPolicy: Default`, namespace-scoped application reads and the `traefik-edge` ingress class. The home controller explicitly watches class `traefik`; this setting is persisted in the k3s HelmChartConfig and `ansible/playbooks/k3s.yml`.

Selectorless Services and EndpointSlices route to the existing listeners at `10.250.0.2:18082`, `:12096`, and `:32087`. They do not route VPN traffic through the home ingress, CoreDNS, NFS, or a ClusterIP backend. The controller contacts the Kubernetes API directly at `https://10.250.0.1:6443` over WireGuard: the API Service ClusterIP was unreachable from the VPS during migration. Existing routes are held in memory, but this is not a guarantee of cold-start recovery without the control plane.

TLS uses `vpn-edge-tls`. The existing Caddy certificate was imported privately for staging, then a namespaced cert-manager Issuer successfully issued a replacement using HTTP-01 and ingress class `traefik-edge`. The challenge solver is placed on `socrat-2`, and HTTP redirect priority allows challenge requests through. Certificate renewal still requires the control plane and cert-manager. The controller retains HTTP/3 on UDP 443 and removes the request read deadline for the VPN transport.

The container runs as UID 0 with all capabilities dropped except `NET_BIND_SERVICE`, no privilege escalation, and a read-only root filesystem. The mirrored image could not bind privileged ports as UID 65532 even with the added capability. The first live attempt was rolled back to Caddy; the corrected setup was tested on loopback ports 81/444 before the final cutover.

Reapply from `ansible/`:

```bash
ansible-playbook playbooks/vpn-edge.yml
```

`vpn.yml` imports this playbook after deploying the VPN. `apps.yml` includes the new chart and no longer includes Caddy. The dedicated edge playbook refuses to compete with a running Caddy deployment and verifies certificate readiness. No database or client configuration migration is involved.

Validation compared all 15 primary subscriptions (79 normalized links) before and after the switch, ignoring only the existing randomized Reality `sid` field. All 15 JSON subscriptions also matched the direct backend, and the configured panel path returned HTTP 200. A real Xray Trojan-over-WebSocket/TLS client fetched an HTTPS target successfully through both staged Traefik and the public port after cutover. Both 3x-ui pods retained their running processes without restarts. The public HTTP redirect and certificate issuance were verified. A home-network outage or VPS reboot was not part of this test.

The old `/srv/caddy/data` and `/srv/caddy/config` directories remain as recovery data, with no Caddy process using them. To roll back the proxy, recover `charts/caddy-edge` from Git history, stop Traefik and wait for its pod to terminate, then deploy the old Caddy chart against those retained directories. Never run both proxies on the public ports concurrently. Keep 3x-ui pods and their databases running during a proxy rollback.

## Primary application upgrade to 3.10.2

Applied on 2026-10-15 using `playbooks/vpn-upgrade.yml`. The primary image is
pinned to `ghcr.io/mhsanaei/3x-ui@sha256:6c7e73c5bc4b6d7d70866616f78d6c9866b4904defad3077c1e2b5c1c89c2ec1`
from the upstream `v3.10.2` release. The former compatibility container is not
deployed; its separate database and runtime mounts are retained for rollback.

Run from `ansible/` with an inventory that can reach both the VPS and controller:

```bash
ansible-playbook playbooks/vpn-upgrade.yml --ask-become-pass
```

The playbook requires normal Kubernetes operation, downloads the new image
before downtime, validates the chart, and verifies an authenticated public VPN
request. Under the watchdog lock and maintenance marker, it creates consistent
private SQLite backups and subscription/configuration fingerprints, prepares a
separate dormant runtime, and applies the Helm upgrade with atomic rollback.
It checks configuration and subscriptions before replacing the dormant primary
runtime, then tests native recovery with isolated networking and database copies.
The watchdog resumes after maintenance. Failures restore the previous Helm
revision and recovery runtime; database backups are never restored over live
writers. A future schema-changing upgrade needs its own database rollback review.

At that upgrade checkpoint the application reported 3.10.2, both containers are Ready, the authenticated
public Trojan TLS/WebSocket probe passed, and native recovery validation passed.
Backups and the previous dormant runtime are retained on the VPS at
`/var/backups/homelab-vpn/upgrade-8ocf8AuD`. Chart rendering and VPN verifier/failover
tests passed (33 tests), along with Helm lint and Ansible syntax validation.

### Disposable userspace client preflight (2026-12-03 UTC)

Upstream amnezia-vpn/amneziawg-go tag v3.1.20261116 resolved to
`08fe3d33bbb116be09a6183d02609311b8b0c9e8`. Using Go 1.27.4,
`go mod verify` passed. The Linux arm64 device test binary passed both
TestTwoDevicePing and TestAWGDevicePing (both directions) inside an offline,
read-only Alpine container with all capabilities dropped. These are upstream
fixture peers, not x-ui profiles. The separate manual handshake test is skipped
by upstream and is not counted. No TUN, kernel module or node install was used.

Moscow reports x86_64. A static Linux amd64 executable cross-built from the
same checkout (CGO_ENABLED=0, go build -mod=readonly -trimpath) hashes to
`985ef484974e97949c969f0e26858d577485e7dc6e2a139d9a8156dd258cbaaf`. Build success is not a Moscow execution test or proof of
compatibility with the actual listener. Do not copy a personal profile. The
remaining gate is an authorized disposable peer per protocol, a private-only
client route, verified payload plus revocation before any public port change.

At 00:42 UTC the amd64 daemon digest also matched on socrat-4 and its version
command ran. An amd64 test binary from that checkout passed TestTwoDevicePing
and TestAWGDevicePing on the node inside an unprivileged user/network namespace
with only loopback up. The tests used real UDP sockets and channel TUN fixtures;
neither contacted the candidate Service. Both executables and their temporary
node directory were removed. The host network, x-ui and relay were unchanged.

### Handoff for the two disposable panel peers

On 3 December the running primary returned `3.11.0` from `/app/x-ui -v` and
its Deployment image matched the primary digest in `charts/x-ui/values.yaml`.
Do not use the historical 3.10.2 checkpoint as the current UI contract. Upstream
[v3.11.0 client controller](https://github.com/MHSanaei/3x-ui/blob/c621ba9014a6aa21fd7c9ecf45655e44e24ebf13/internal/web/controller/client.go)
has individual create and delete operations. Its client UI supports per-peer
configuration; a full database or all-clients export is not needed. Source
inspection and a version read do not authenticate an operator to the panel.

Use the native panel's authorized operator session to create two distinct,
uniquely named disposable clients, each attached **only** to its intended
existing inbound (WireGuard 32085 or AmneziaWG 32086). Do not edit the inbound
listener, attach a real subscriber, or use an existing client's keys. Let the
panel allocate peer addresses. Transfer only the two per-client configurations
privately to a disposable witness directory (0700; individual files 0600).
Record only node, file paths and nonsecret fixture labels in the handoff; do
not paste subscription URLs, QR codes, cookies or config contents. On expiry
or abort, remove only those two named clients in the panel and destroy files;
record revocation separately from a successful payload test. A DNS response
outside the tunnel, or directly from the NL backend, does not pass the gate.

Use the [interface-bound payload witness](../../../deploy/public-web/vpn-payload-check/README.md)
for the isolated client's HOME DNS checks. A successful ordinary `dig` from the
host is not a substitute; creating the authenticated tunnel is a separate step.

**Do not request an administrator bearer just for two profiles.** In the
[verified version's scope middleware](https://github.com/MHSanaei/3x-ui/blob/c621ba9014a6aa21fd7c9ecf45655e44e24ebf13/internal/web/controller/api.go),
monitor cannot create/delete clients. The node-sync allowlist includes individual
client creation and deletion, but not individual client link retrieval; it also
permits unrelated inbound changes and Xray restart. Node-admin is no narrower.
None of those scopes is a two-peer, two-inbound grant. Token lifetime limits time,
not accessible resources. Prefer an operator exporting just the two synthetic
profiles via the already authorized UI and retaining responsibility for revocation.
Do not work around the missing link permission with a full inbound/client export,
node credentials or a database read. No panel call is required to verify these
upstream scope definitions.

### Private Moscow authenticated payload and revocation — 3 December 2026 UTC

Created two temporary clients through the primary UI, each attached only to
its designated inbound. The ready `traefik-moscow` Service endpoint was on
socrat-4. On that node, a disposable unprivileged user/network namespace ran
the pinned userspace client. An inherited connected UDP socket relayed only
encrypted datagrams to 10.43.141.219:32085 or :32086. No default route in the
namespace; the sole non-loopback route was HOME DNS /32 via the proof tunnel.
Both peers produced a fresh handshake and the interface-bound witness verified
HOME authoritative SOA over both UDP and TCP. WG: 7 outbound / 6 inbound outer
datagrams, serial 1796290649 twice. AWG: 14 / 6, serials 1796290649 and
1796290679. The initial AWG client setup rejected the UI's on/off boolean
spelling; translated it to the equivalent UAPI boolean before testing.

Removed both named clients in the UI. With fresh client processes and the same
profiles neither peer received a response or established a handshake; neither
DNS transport passed. Removed both witness directories. No public socket owner,
DNS publication or host routing change. This proves private authenticated
payload and fresh-handshake revocation, not existing-session termination,
fixed-tuple public continuity, rollback, or sole-survivor acceptance.

### Old public Moscow owner baseline — 4 December 2026 UTC

Two fresh, individually enrolled synthetic clients from HOME used fixed outer
UDP ports 49085/49086 to Moscow 32085/32086. Each established a fresh encrypted
handshake and received verified HTTPS 200 from example.com through its tunnel.
Both also returned the expected authoritative alchemmist.xyz SOA over UDP and
TCP from ns3 (serial 1796377065). The encrypted UDP socket was opened before
entering a disposable network namespace; only the proof interface had the /32
routes to the selected HTTPS and DNS destinations. No host routing change.
The original HOME SOA target failed on both transports through both tunnels;
the same target also timed out when queried directly from NL. The ns3 result
is a separate positive control, not a HOME success or a provider diagnosis.
These are pre-handoff observations only, not post-cutover or revocation proof.

On socrat-0 the pinned amd64 daemon above was staged in an unprivileged
commissioning directory. A real TUN trial passed both directions with fresh
AWG handshakes: two daemons, separate payload namespaces, loopback-only UDP
transport, private mount of `/run`, no module or host route change. The HOME
forced-command candidate now uses this userspace transport for AWG. Its fixed
install path is `/usr/local/libexec/amneziawg-go-witness`; provision only the
verified digest above. The dedicated `awg.uapi` profile uses UAPI fields (no
`set=1` header), one fixed Moscow endpoint and `allowed_ip=1.1.1.1/32`.
Do not use a subscriber profile. This trial was not a public path receipt.

Moscow's dedicated witness key uses the HOME `homelab-vpn-witness` SSH user,
not root. The source-restricted forced command accepts only `verify-fresh-tunnels`
and reads a single systemd socket response. No shell, sudo grant, forwarding
or change to sshd root-login policy. The socket limits concurrency to one;
only the exact positive response counts. A successful SSH exit with empty
output is not evidence. The socket alone does not provision panel peers.

Dedicated WG and AWG client profiles from the two individual 3x-ui rows were
sealed in the browser to the HOME import public key. HOME stores private
witness profiles root-only with the target /32, fixed Moscow endpoint and no
host routing change. WG returned a fresh handshake and payload on the current
owner. AWG requires the exported header-protection, padding, timer and boolean
parameters in addition to J/S/H/I fields. Even after the userspace device
accepted its full profile, the payload check failed. The combined witness
correctly withheld success; no withdrawal or ownership claim was attempted.

Public baseline on the current owner: direct invocation of the HOME verifier
created fresh WG and AWG devices and received a complete TLS-verified HTTPS
200 trace through each interface with the expected NL source 109.120.141.60.
Neither DNS control qualified; an AWG HTTPS request for a larger page returned
headers before timeout. The small response proves real data, not all payload
sizes. The restricted Moscow invocation did not return the required receipt;
do not start a handoff on the strength of the direct run alone.

With failure-location logging enabled (protocol and source location only, no
client material), the installed restricted request from Moscow returned zero
on the unchanged Kubernetes owner. A failure immediately preceding this run
remains unexplained. This is a positive baseline, not a transfer receipt or
a reliability estimate. Do not retry a failed witness during a transaction to
turn it into a commit.

### VPN certificate renewal through the Moscow owner (#1045)

The original issuance above predates the Moscow public listener. The current
VPN name is not a fleet web host. TCP/443 SNI passthrough does not route
HTTP-01. The Moscow file provider must send **only** GET requests for the
VPN authority and a single 43-character base64url challenge token to the
fixed edge mesh listener on TCP/80, preserving Host. The length matches the
observed Let's Encrypt token, not a universal ACME guarantee. If the issuer
changes format, review its contract rather than forwarding an entire prefix.
The edge Ingress selects the current solver, not a pinned solver Pod or NodePort.
Do not add this name to the managed browser or redirect lists.

Before approval check direct ownership, peer 4 to 2 connectivity and solver
readiness. Both Moscow controllers consume `moscow-local-sni`; the public
owner watches the projected directory. Treat a ConfigMap change as live routing,
not as a harmless staging step. After normal reconciliation check provider
reload errors and existing TLS passthrough. For an active challenge compare a
single GET with the original Host on the public and mesh entrances; check the
expected key authorization privately without following redirects or logging
paths, bodies or tokens. Once the challenge disappears, use the new Certificate
revision, later expiry and served certificate instead. `Ready` alone can still
refer to the old certificate. No manual issuance, deletion or owner restart.

If unrelated traffic changes or the provider rejects the graph, revert the
router and its service together and verify the previous graph. This restores
the prior renewal gap; retain the expiry escalation. A bootstrap TLS timeout
on node 5 is a separate incident, not a test of this HTTP route.
