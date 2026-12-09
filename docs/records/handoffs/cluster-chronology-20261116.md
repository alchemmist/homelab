# Historical context archive —16 November 2026

**NOT the current-state entrypoint.** This preserves the former chronological
context unchanged below. Sections describe different checkpoints and can
contradict later placement. Start with [current context](../../platform/system-overview.md). Do not
replay commands or infer present authority from a historical recovery claim.

---

# Socrat: current context

## Management RAM move —16Nov, COMPLETE / CURRENT

Explicit owner request: Rancher1→5 and Argo application-controller0→5 accepted.
Both exactly1Ready/restart0, Applications Synced/Healthy/operationsSucceeded.
Argo other components remain0; webhooks0/3, Grafana1/VPN2 unchanged. Exact Argo
chart10.11.6/Rancher2.15.2, original UIDs/full container specs preserved. Rancher
local vendored chart adds optional Pod-only verified issuer alias; baseline
render byte-identical upstream. Old imperative Ansible upstream upgrade retired.
Rancher1replica preferred anti-affinity permits maxSurge1/maxUnavailable0 updates.

Incident: first5 Pod preceded local chart/source propagation, ignored issuer
alias; native login impaired approx14:12–14:22MSK despite readiness. Old required
anti-affinity blocked replacement even after incoming preference change. Ordinary
source-owned recovery via1 drained old rule, then final5 accepted; two UID-tested
placement patches matched published source; no forced Pod deletion. Real final
native discovery200,3correctHTTPS/callback/PKCE302, Authentik browser form clean;
no owner callback impersonated.41staticSecrets exact,58identity objects same
UID/body/count, full OIDC AuthConfig unchanged. Dynamic serving-cert leaf alone
updated Pod SANs: same private key/CA trust, original-root verify passed.8tests
pass; diagnostic removed. Full incident/rollback/receipts/RAM caveats:
[historical management handoff](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/vm105-management-20261116.md); this supersedes Rancher-on1 recovery below.

RAM: relocated baseline consumers1428Mi(controller)+1313Mi(Rancher);14:31node0
18457Mi58%,1 7817Mi51%,5 7197Mi18%. Host net reductions526/927Mi versus prior
single sample are not2.7GiB proven savings; other processes/cache vary. Current
moved Pods927/1331Mi on5. Sustained measurement/VM DR/relay HA remain separate.

## Stateful application batch —16Nov, COMPLETE / CURRENT

Owner's entire6position batch completed: Wishlist, Wiki runtime, Monori back+
sync, SPI worker, format-quorum and LiteLLM branding all5, each single Ready
Pod/restart0 at closeout.9new prebound Retain local PV/PVC pairs. Original
claims/PVs retained (SPI/branding Delete explicitly protected as Retain), stale
after5 writes. Monori frontend was already5 and unchanged. LiteLLM+Postgres
Deployment UID/full specs unchanged; DB0. RustFS stays0, external dependency.

Each writer stopped before final cold backup. Independent controller archive,
VM staging SHA and exact restored file/mode/UID/GID/xattr/SQLite seals verified
before activation. Wiki includes accounts, accepted live snapshots/pointer,
Git objects/history/outbox; validator and5Git SSH read passed. Original observer
OIDC/roles/secrets preserved, scoped issuer alias verifiedTLS, public read+
Authentik form clean. Monori all15table hashes/integrity/FK match; ALL6encrypted
credential/session payloads decrypt with existing read-only key, no key creation
or bank call.2connected/1error bank states pre-existed; no OTP/sync test.

SPI naturally drained before successful stop; copied pending link retry state,
not deleted backlog.1654old terminal jobs retained, no increased attempts/replay.
Actual5health/models/Grafana/S3 health/authenticated GitHub read200. format all3
NFS0 volumes truly copied local5; GET tests/formatter/config APIs200, no test-run
or publication. Branding ALL4public HTTPS asset hashes match original9258704B.
6newly moved Deployment UIDs/full container specs unchanged. Service UID/VIP/
full specs all checked.12Secret checks:11static UID/data same; SPI GitHub token
normal broker renewed, same UID/key names. Broker finally1; no SA/RBAC changes.

**SPI collateral disclosed:** first ordinary Service pause raced new live owner;
old worker stayed1, callbacks restored. Authoritative n8n08:39–08:43Z audit:
1success +1error, NodeApiError/Analyze Incident/refused+timeout, consistent with
pause. No manual rerun/edit/fake green. Later double-idle controller held ONLY
SPI reconcile briefly, quiesced+rechecked0jobs/owners/live link leases before
source replica0, then released hold. Helper refuses already-migrated node.
No force deletion/grace reduction. Shared nodeName briefly affected broker
spec5; fixed f5f8204f to independent brokerNodeName1. Last scheduled09:00Z Pod1,
no broker execution5 observed. All five remaining Argo apps Synced Healthy;
Wishlist baseline old ConfigMap OutOfSync persists, not blanket-pruned.

Key sources: Wiki256adf5e/8517dad9; Monori328f19e8/38afbf14;
format d10272b0/6e4e37f6; branding1f44a259/f47b2615;
SPI ee12cbc6/c7ce5063/ee54c7be merged fbf1d12a, broker correctionf5f8204f.
Concurrent owner Wishlist image releases merged, not owned/accepted here.
Legacy format Ansible imperative stale-NFS deploy retired in favor of targeted
existing Argo refresh.18targeted tests pass. All7remaining diagnostic Pods gone.
Private0700/0600 evidence: ~/Library/Application Support/homelab/vm105-stateful-20261116/.

Current5 data is authoritative; rollback AFTER writes needs fresh consistent
reverse handoff, not old claim restart/git revert alone. No manufactured
publication, inference, bank sync, account/MFA or workflow test. Human callback/
editor/account acceptance remains owner-led, SDK config is not server-child
trace proof. VM full backup/independent restore/cold boot still outstanding;
relay0 non-HA dependence unchanged. [Full handoff, hashes, incidents and
rollback](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/vm105-stateful-20261116.md).

## Four additional stateless moves —16Nov, CURRENT

Owner approved exactly blog-updates-worker1→5, wiki-openapi-worker1→5,
spi-queue-ui3→5 and Monori frontend0→5. All4one Ready/restart0 Pod on5.
Monori back/sync+hostPath data remain0; SPI worker/storage remains1; its broker
unchanged. UI apps Argo Synced Healthy; workers deployed from canonical Git
manifests (do not falsely claim Argo ownership). Source b0526df3/c186c494,
guarded handoff fix4aecc85e. No image/business-code/resource/grace/write-mode
changes. Services UID/VIP/full specs restored exactly.6static Secrets UID/data
same; wiki GitHub token legitimately broker-renewed (same UID/key names).

Workers quiesced via exact temporary Service selectors, old PID1 handler
threads confirmed idle before ordinary single Recreate; no forced Pod deletion
or workflow replay. Service pauses39.9s/48.6s, plus first2.1s attempt aborted
before Deployment change because EndpointSlice endpoints=null. Service restored
in finally; null handling fixed/tested before retry. n8n workflows remained
active; read-only authoritative SQLite showed no executions during maintenance.
Not zero-downtime acceptance for arbitrary incoming callers.

Actual workers health200/GitHub authenticated GET200/models200; missing worker
token403 (no stage runs or inference). SPI UI-only issuer hostAlias auth.socrat
→Traefik10.43.218.222, same verified TLS/issuer/callback/S256, unchanged NP/group
policy. New UI backend read-only list200; anonymous UI API401. Clean browser
Authentik form, no JS/request/5xx errors. Normal process-local UI sessions may
require login after restart, no role/account reset. Monori landing/login form
clean; actual frontend nginx→back0 schema200/private snapshot401, public401;
no personal account/data/import/sync touched.3unique-label preflight Pods gone.

5targeted tests pass; existing SPI OIDC suite15pass/1pre-existing stale test
expects OIDC disabled even though baseline/live already enabled. Reproduced on
clean d11079aa, not hidden by changing auth. Relay0 dependency and all previous
DR/telemetry caveats remain. Exact receipts, pause/rollback details:
[four-app handoff](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/vm105-four-stateless-20261116.md).

## Application retry after transport repair —16Nov, CURRENT

Owner authorized remaining app moves. Renderer1→5 (97be7597), LiteLLM0→5
(896be5b7); LMS already5 unchanged. All3one Ready/restart0 Pod, Argo Synced
Healthy. Grafana+alertGraphs adapter remain1, LiteLLM DB0, LMS DB/CNPG existing
primary3/healthy3of3; Rancher/img-proxy/vLLM untouched. Exact images, Deployment
UIDs,10Secrets UID/data, PVC UIDs, DB/Grafana/CNPG specs, mTLS/SDK/env/issuer
alias preserved. LiteLLM1.105.1,7260s grace, no migration Job, explicit
DISABLE_SCHEMA_UPDATE=true; Prisma before/after195 migrations,0unfinished.
Old0 Pod exited naturally, no force/grace reduction, no data handoff required.

Real renderer first15s-deadline request500 (cause not proved), subsequent normal
request and six15s-deadline PNGs succeeded, latest5.1–7.5s. Do not claim zero
render failures/SLO acceptance. Six clean-browser contexts loaded140 JS/CSS
responses and native SSO form each, no JS/asset HTTP errors; three also had
ERR_ABORTED login-document/branding-image cancellations (not RSC, cause unknown),
three wholly clean. No old bulk-JS stalls. Human callback/account acceptance
not impersonated. DB read-only SELECT1, existing WebUI key models200, LMS queue
currentlyempty, callbacks+S256 verified. Existing synthetic invalid-model SDK
probe400/export success; Tempo probe root seen but actual LiteLLM server child
NOT independently verified. Do not equate preserved env with full SDK proof;
no real/paid inference generated. No new test Pods/keys or network changes.
Current authority, exact receipts, caveats and rollback:
[application retry handoff](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/vm105-app-retry-20261116.md).

##1↔5 transport mitigation —16Nov, CURRENT

Owner-authorized router admin investigation completed. Direct WAN→Wi-Fi1 UDP
still loses~30%; disabling5GHz aggregation and separate source-restricted,
port-preserving UDP51835 echo (100/63) did not help. Both experiments reverted;
all10 original forward rows restored, aggregation enable. Exact router/AP vs
upstream root defect NOT proven; no firmware/reset/router reboot/hidden
superuser Telnet enablement. During radio A/B, standby lms-ha-2 liveness restart
at23:37–23:39UTC observed; final CNPG healthy3/3, primary lms-ha-1 on3. Do not
claim every workload remained restart-free throughout the radio experiment.

**DEPLOYED mitigation, not the earlier SSH design:** only5 peer1 endpoint now
10.250.0.1:51835. Existing healthy5↔0 WG carries inner unchanged1↔5 ciphertext;
keyless DynamicUser UDP relay0 accepts only10.250.0.41:51830, fixed LAN source
192.168.0.23:51836 →192.168.0.24:51830. No public5 listener/address, new public
router port, key/AllowedIPs change, copied operator key or TCP HOL. Explicit0
dependency; NOT HA. Other peers/native1↔2 GOST/TLS untouched. Router credentials
were owner-provided privately and inspection completed; earlier unavailable-
credentials notes below are historical.

Host loss0% both directions; max-size DF1392 payload100/100 after deployment;
real Pod six8MiB transfers passed SHA in~2.6–3.0s each,~22–25.5Mbps (30Mbps VM
cap), repeated successfully after relay-only restart. Restart caused6/120 probe
loss briefly, then recovered; not zero-downtime acceptance. Temporary Pods,
policy, native probes removed. Canonical inventory endpoint + relay unit/playbook
+ narrow root-only endpoint helper/backup/rollback in Git. No WG/K3s/app restart
for transport deployment; application retry was subsequently authorized and
completed (see current application section above). Transport-only snapshot
was LMS5/LiteLLM0/renderer1. Source/health/limitations/collateral event:
[repair handoff](wireguard-1-5-router-repair-20261116.md).

##1↔5 NAT-only follow-up — historical, transport status superseded

OWNER CLARIFICATION:5has NO public reachable API/address/listener, inbound access
is through WG.94.29.124.139 was NAT EGRESS only; never propose public5listener.
Same-flow plain UDP128byte test:5sent40,node1received28, simultaneous WG40/28,
zero capture drops. Not just WG decryption/MTU. Full100packet alternating A/B:
direct5->homeWAN51831->Wi-Fi1=82/100;5->homeWAN51830->wired0=100/100; fixed
LAN0->Wi-Fi1=100/100. Only tagged synthetic payloads temporarily relayed, no real
WG/production packets rerouted, no public port opened, no identity/route changes.
Confirms working candidate path via0, narrows direct WAN-forwarding-to1 problem;
port-specific upstream vs router/NAT/hardware forwarding/AP root defect still NOT
proven.3-end capture did NOT see misdelivery0 but node0 capture drops make that
negative inconclusive. ARP announcements/neighbor MACs normal in bounded window.
Production workaround DESIGN only:5outbound authenticated SSH to existing0TCP2222
(3banner probes0.023–0.031sec), dedicated restricted transport key/user, fixed
loopback UDP-over-stream bridge to1LAN, only5peer1loopback endpoint, same WG keys/
AllowedIPs/end-to-end ciphertext, no public5inbound/new public port. Requires
explicit0dependency/HOL trade-off, supervision, canary and operational approval;
NOT deployed, never copy operator private SSH key. Router-native repair needs
router admin access/counters and WAN/LAN capture or Ethernet A/B; credentials not
located, don't guess defaults or request password in chat. Existing1<->2relay
unchanged. All exact /run probes/results cleaned on0/1, private receipts retained.
[Full evidence and repair options](wireguard-1-5-nat-followup-20261116.md).
No retry of prior three-app moves; unrelated Venice API/monitoring work untouched.

##1↔5 direct-path diagnosis —16Nov01:34MSK, historical evidence

Direct WAN UDP toward1 has confirmed underlay loss, BEFORE WG decryption, not just
Flannel/app issues. Correct host1 WG address10.250.0.3 (not.11), Arch laptop with
wlan0, NOT an OpenVZ container.5 peer1 endpoint109.173.40.247:51831 ->home NAT ->
192.168.0.24:51830. Mesh does NOT automatically use peer2's TCP/TLS relay for5.
40packet controls:1->5 WG32.5% loss,1->0 WG/LAN and1->router0%; separate0->5
40packet0%;5->1 tiny packets15–50% in bounded runs. At20% loss guest5 RX/TX
0.131/0.280Mbps, far below30Mbps cap, guest drops0. Not a CPU/RAM shortage.
Matched header-only two-end capture:5 sent20encrypted UDP probes,1 wlan received
17exact matching transport receiver-index/counters; same3ICMP requests missing;
all17received decrypted/replied. Reverse overlapping encrypted counters20/20
arrived5. Packet-socket capture drops0. Fault localized between5 virtual NIC TX
and1 physical NIC RX, includes hypervisor/underlay/NAT/AP; exact device/firmware/
provider cause NOT proven. Node1 Wi-Fi-39dBm, power-saveOFF; LAN controls healthy.
Existing k3s-ha.md ALREADY documents unrepaired1<->VPS directWAN UDP failure,
MTU/offload/port/band experiments ineffective, TCP healthy. Existing authenticated
pinned GOST TLS workaround covers ONLY1<->2, not5. Preserve its guard/timer/auth.
Separate WG MTU65456/Flannel65406 on1 over1500wlan is real; localhost relay and
wg-quick auto-MTU are plausible provenance, not captured startup proof. Don't
pretend this explains tiny-packet loss or restart mesh/K3s/resize live Pod veths
without a reviewed maintenance/rollback procedure. Prior MSS trial fully removed.
No production network or app placement changes this diagnosis; one bounded
hostNetwork NET_RAW-only no-SA/no-mount header capture Pod deleted. NetBird policies
not expanded. Detailed [evidence and next decisions](../incidents/wireguard-1-5-packet-loss-20261116.md):
physical Ethernet/router capture A/B or separately approved scoped1<->5 TLS
transport; preserve identities, no arbitrary relay or broad route/firewall opening.
LMS stays5, LiteLLM0, renderer1, Rancher1; additional moves remain gated.

## LMS move accepted; LiteLLM/renderer recovered —16Nov00:52MSK, CURRENT

Only LMS web worker accepted on5 from this three-component attempt. Same image,
Recreate single worker, empty submissions before/after, read-only original DB OK;
no data/PVC copy. Existing lms-data claim remains retained/unmounted. Per-Pod
hostAliases auth.socrat.alchemmist.xyz ->10.43.218.222 preserves HTTPS issuer/SNI,
callback/PKCE/groups. Real clean Chrome reaches full Authentik LMS login form.
LiteLLM RETURNED0 after repeated large UI JS stalls on5; image-renderer RETURNED1
after real alert render429/500/timeouts on5. Green Pods and one successful PNG had
been insufficient. Final three apps Ready/restart0/Synced/Healthy; Grafana and both
checked DB Deployment UID/spec unchanged,10Secrets UID/data equal, all original
PVC UIDs preserved. Final existing WebUI key models200; LiteLLM clean Chrome
SSO button now reaches full IdP form; renderer1 real PNG200/12840bytes/1000x500.
No paid inference, user impersonation, artificial exercise or workflow rerun.
Native final human LMS account/grant confirmation remains with owner.
Bulk path measured: same229044byte JS Pod0->Pod5 0.072/0.150sec, Pod1->Pod5
5.753/15.345sec; public assets sometimes partial after15sec. Node1 WG/flannel
MTU65456/65406 observed, node5 Flannel1370; exact root cause NOT proven. A narrow
node5 MSS1240 experiment did not improve it; both exact owned rules removed,
absence verified and script deleted. No permanent network/MTU/WG/DNS change.
Defer additional bulk/UI-heavy moves until1<->5 overlay path is diagnosed; do not
mistake free CPU/RAM for networking acceptance or clear other node5 traffic classes.
LiteLLM remains1.105.1, exact pinned upstream chart now at charts/litellm with two
minimal template extensions and all165stock hashes. Default render byte identical.
No-hook placement guard pins image, normal upgrades MUST review/re-enable migration
handling. Explicit original DISABLE_SCHEMA_UPDATE=true retained; zero newly applied
or unfinished Prisma migrations during handoff; latest Argo operation had no Job.
Main Ansible now uses canonical platform values/local chart; legacy monitoring
OCI upgrade refuses to undo Git-owned configuration. Full browser/API/SQL receipts,
rollback chronology and limits: [handoff](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/vm105-lms-litellm-renderer-20261116.md).
All five probes removed, no forced production delete/blanket sync or unrelated
monitoring edits. Earlier four-app5 data authority and Rancher1 recovery unchanged.

## Rancher login recovery —15Nov22:29MSK, CURRENT

Rancher temporarily RETURNED to socrat-1, single non-HA replica; node5 rollout
was NOT accepted for native login. Pod Healthy/ping200/API401 had missed OIDC.
Actual native /v1-oidc/genericoidc on5 generated a BAD relative /v1-oidc/?client_id...
redirect because Rancher2.15.2 ignores FetchAuthURL discovery errors there.
From5 public IdP IPv4 TCP connection times out; IPv6 has no AAAA (not IPv6-only).
Same exact image on1 connects but default CA lookup fails; existing image OS bundle
/var/lib/ca-certificates/ca-bundle.pem works. Source now pins Rancher1 and sets
ONLY SSL_CERT_FILE to that existing bundle; TLS verification stays ON, no new CA,
issuer/client/Secret/users/roles/accessMode/callback changes. Full authconfig JSON
before/after EXACTLY unchanged; Deployment UID/image/prior env retained. Actual
new Rancher Pod IdP discovery200;3real public login starts now redirect to HTTPS
Authentik with S256 and exact previous client/callback. Real user login awaits
owner confirmation, not impersonated. No local-password workaround/auth bypass.
Other four moved apps, n8n, PR Agent, blog/home remain on5. Do NOT move Rancher
back to5 until actual IdP transport AND complete native login have been proven;
private internal test works only with the existing OS CA bundle, but upstream
Rancher chart2.15.2 has no hostAliases value (unlike our WebUI chart).
[Recovery, receipts and limits](../incidents/rancher-login-recovery-20261115.md).

## Four app handoff to VM105 —15Nov, CURRENT

Open WebUI + Open Terminal + SearXNG + Umami APP now single Ready/restart0 instances
on5; four Argo apps Synced/Healthy. Umami PostgreSQL stays0; WebUI private HTTPS
redirect adapter stays0 with original10.250.0.1:18080. Compute/data moved, routes,
images and7existing Secrets/UIDs/data preserved. WebUI users3/chats21/files131;
Terminal2.5GB/8314entries restored and cold hashes/owners/modes/xattrs matched.
New Retain local PV/PVC open-webui-socrat5 and open-terminal-socrat5 use dedicated
/mnt/files/homelab/{open-webui,open-terminal}/data. Original claims/PVs retained,
UIDs unchanged, old PV reclamation tightened to Retain; old data is STALE recovery,
never restart/repoint blindly. Node5 now sole authority; rollback needs fresh handoff.
Native OIDC initially timed out through public edge; WebUI-only hostAliases now
maps auth.socrat.alchemmist.xyz to existing Traefik Service10.43.218.222 with SAME
HTTPS issuer/SNI/callback/PKCE/roles. Discovery TLS and login redirect pass; update
alias if that Service IP changes. No global DNS/VPN or TLS bypass. Real-user login
not impersonated. Native SDK/mTLS/env and7200sec graceful shutdown preserved.
WebUI->saved Terminal authenticated file read/hash and LiteLLM model list pass;
Terminal anonymous401/untrusted Pod ingress/private API egress denied, PyPI200.
Umami SELECT1 on old DB succeeds; public TLS roots and native auth boundaries pass.
Search yields Bing results BUT Brave429 on5 (old1 comparison Brave works/Bing timeout);
not both engines healthy, not solved by migration, no engine disabled/alert muted.
Cold full archives on0 plus verified VM staging; controller Terminal partial is NOT
backup. One-off artifact-only transfer key/receiver/private file removed. Own helpers
cleaned. Main WebUI/Terminal downtime~20:34–21:34MSK due transport; OIDC rollout21:51.
VM regular backup/cold-boot/full restore still unproven; legacy node0 WebUI upgrade
playbook fails closed and needs VM-aware backup adaptation before use.
[Acceptance/backups/rollback](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/llm-apps-vm105-20261115.md).

## Browser authentication audit —15Nov2026, CURRENT

Read-only live routes +46 anonymous GET checks distinguish actual auth from
Dashboard cards. n8n/Umami/Kuma Admin/Syncthing/VPN have NO current Authentik gate;
n8n and Umami private sample APIs401, Syncthing status APIs403. Native Kuma
Socket.IO handshake200 is NOT proof of admin access; event authorization untested.
Search is public200. Older Kuma/Syncthing/Search personal-MFA claims below are
superseded for these current public routes. Grafana/Argo/Harbor/LiteLLM/LMS/SPI/Wiki
actual SSO endpoints redirect to Authentik; Wiki public read remains intentional.
RustFS root ForwardAuth, Reader own session check. Historical Chat503/replicas0
snapshot was DURING the owner-approved VM105 handoff, not a continuing outage:
WebUI is now Ready on5 and native OIDC HTTPS/PKCE redirect passes (handoff above).
The audit itself did not change/restart apps or write workflows/APIs; no blanket
gate, provider/user/Secret changes were made. Decisions for human/machine
path separation and desired gates remain PENDING. [Audit and evidence](browser-auth-audit.md).

## blog + socrat-home moved off2 —15Nov, accepted

Owner approved replacing node2 replicas with VM105, retaining two replicas each.
NOW blog on0+5; socrat-home on1+5. Owning deploy values enforce eligible hostname
pairs; both charts required anti-affinity, rolling maxSurge0/maxUnavailable1.
Initial blog surge deadlock corrected in Git (old0/new5 stayed Ready); both now
rolled out, Argo Synced/Healthy, four Ready/restart0 Pods, no blog/home Pods on2.
Individual Pod HTML + two Ready endpoints each verified. Repeated public HTTPS
roots200 (blog/www/home), home favicon/wallpaper/font200. Images/Secrets/routes/
content unchanged; no DB/PVC transfer, VPN/etcd/other apps untouched. Source
019276cd +9a931d46. [Acceptance/rollback](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/static-apps-vm105-20261115.md).

## External password self-service — CURRENT

Argo `password-self-service` Synced/Healthy: /change-password on auth domain.
Separate nonroot nginx mini-page checks native Authentik cookie, redirects to
normal login and back; top-level redirect (iframe blocked by native X-Frame-Options DENY) renders authenticated-only
password/repeat flow in existing theme/random background. No admin token or
password processing in mini-service, External/groups unchanged. Native fixture
update/CSRF/mismatch/success tests passed; fixture deleted. Owner now reports
“seems to work now” after fixes: no iframe (native DENY preserved), constant public
HTTPS redirects (no internal :8080). Argo verified at4216e51c Synced/Healthy;
authenticated External HTTP redirect probe passed. Full real-human password
change/logout/re-login/MFA cycle not independently confirmed. Native submit label Continue,
heading Update password. Authentik Dashboard now has providerless English
**Change password** card in **Account**, no new groups/provider/admission bindings.
Declarative metadata + bounded controller + standalone Ansible playbook committed;
External /if/user/ restriction unchanged; direct link remains usable.
[Runbook](../../auth/authentik/operations/password-self-service.md). Supersedes earlier
incorrect External /if/user/ guidance; no real human password/MFA changes.

## n8n Google reconnect COMPLETED15Nov; intermittent latency NOT closed

User reconnected SAME Google Calendar account/ePyhkBESw5Ue7EH3 at16:22UTC.
Eight natural Calendar successes16:24–16:33UTC (~1sec); no new error starts
since16:22:44 (before credential update), as of16:34UTC. invalid_grant/EAUTH fixed by native consent, no reset/
new credential ID/SQL writes. New online backup on3 independently verified incl
SQLite integrity, sourceNode5, unchanged key and7/10/1counts. Two canceled runs
hit110sec (existing executionTimeout110), so latency/complete sustained stability
NOT proven. Unauthenticated official-Google HEAD probes reproduce occasional
TLS stalls after successful DNS/TCP, on BOTH default IPv6 and forced IPv4;
IPv6-only fault/DNS-preload remedy not established. No network changes. One Pod DNS probe both Google
hosts succeeded libc43–47ms/c-ares13–22ms; does not rule out intermittent stalls.
No manual speech/workflow run, restarts, alert mute or timeout increase.
googleDnsEnabled stays false. Earlier Google-consent blocker is historical.
[Acceptance/remaining caveat and backup](../../n8n/google-calendar-auth-20261115.md).

## socrat-5 native VM worker ACTIVE —15Nov2026, CURRENT

VM105 now original Node UID bb08e55e-04aa-4049-8348-6572b80b771e, Ready/uncordoned,
Debian13/native6.12, K3s1.36.5, WG10.250.0.41, original SSH keys22/2222 and
NetBird100.100.9.130/state. Direct Mac SSH verified; zsh/Starship/tmux/bottom ready.
Native telemetry queue/cursors/fsync restored, sending/refused0, credential timer
renewed same scoped SA; exporter parent permissions fixed, no failed units.
Pod DNS both CoreDNS+ClusterIP passes;8/8 RustFS negative policy checks pass.
WG5→NL uses existing Moscow relay; only runtime peer5 Endpoint on3 refreshed for
VM's new NAT port, no peer keys/AllowedIPs/firewall/other-node restart. Owner then
explicitly authorized FULL NFS admission: homelab.io/nfs=true, no no-NFS taint;
exact owned legacy admission policy/binding retired (UID/RV preconditions). Actual
nfs-shared RWX PVC on5 passed nonroot write/fsync/read + second-Pod remount/read;
test resources removed, existing Retain semantics preserved (empty test backing
directory only). Persistent K3s+Ansible profile updated; no restart required.
Subsequent explicit owner-authorized application handoff COMPLETED:
PR Agent+n8n Ready on5; Rancher initially Ready2 on1/5, then owner explicitly
requested removing node1 replica: NOW Ready1 exclusively on5 (no HA),
server replicas removed from0/1; hostname affinity permits ONLY5,
all3Argo apps Synced/Healthy. n8n's FINAL quiesced socrat-1 dataset copied/hash/
integrity/key checked to ORIGINAL n8n-socrat5 PV/PVC on VM, actual data on2TiB
/mnt/files with persistent bind and fail-closed K3s mount dependencies.7workflows/
10credentials/1user/6active preserved, key/Secret/PV/PVC identities unchanged.
VM105 n8n DB NOW AUTHORITATIVE with new writes; retained node1 dataset is stale,
never blindly restart it. New online backup from5 to3 independently verified.
[Application handoff/current rollback boundary](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/socrat5-app-handoff-20261115.md).
CT104 was already ABSENT on re-entry (not deleted by this assistant); cold backup
retained/verified. Proxmox onboot1/agent1 set; full VM stop/start to instantiate
agent channel and reboot acceptance still PENDING approval. Regular VM backup
coverage not verified; NFS Pod/PVC acceptance PASSED. Temporary restricted root migration
keys expire16/17Nov; remove after acceptance. Do not restore104 alongside105.
[Runtime evidence, boundaries and remaining gates](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/socrat5-vm-worker-20261115.md).
Earlier paused/CT-active/node5-offline notes are historical, not current state.

## Per-app B2C groups — CURRENT

Applied: 8 isolated app roles for LiteLLM, Open WebUI, Grafana viewer/editor,
Wiki reader/editor, LMS student/teacher. Dynamic catalog/discovery reconciler
creates non-privileged groups; Ansible registration/integration hook applies
reviewed admission automatically, unknown/native-unsupported apps remain closed.
No always-on writer, no automatic human group grants or per-human Git requirement.
Vladislav now ONLY `app-litellm-user`; original LiteLLM account preserved, direct
binding/UUID role exception removed. Native scope/admission tests passed 8 cases
with a disabled fixture (deleted), owner role preserved; live LMS role function
passed. 125 selected offline tests (124 pass/1 skip) + Ansible syntax and live
isolated plan (`changed=0`), final live plan empty. Only Wiki
restarted to read its native role map; no cluster/VPN/host changes. Full browser
JIT/login and universal session/key revocation are NOT proven. Reserved Harbor,
Rancher/Argo/n8n/NetBird/SPI groups are NOT usable B2C grants. Details/triggers/
private receipts: [app access groups](../../auth/applications/app-access-groups.md).
Old hard-allowlisted `prepare_app_iam.py` is historical, not current onboarding.
Functional source: `e38b9053`. Owner subsequently authorized wiki refresh and
publication of all completed work. Local/shared histories integrated by normal
merge, preserving newer remote n8n recovery authority and deployed Grafana status,
plus local DNS/network receipts. No force/reset, runtime migration or blanket
sync/prune. Source publication is tracked by the closeout commit and origin/main;
initial publication-blocker notes are historical. Current B2C entrypoint:
[application access](../../auth/applications/application-access.md).

## LiteLLM: reviewed vladislav onboarding — HISTORICAL, superseded by group migration

Owner authorized onboarding of the existing active external Authentik user
`vladislav`. Exact immutable UUID → `authentik:<uuid>` / `internal_user`, immediate
account creation via supported API with no key, plus exact user app-admission
binding. Owner mapping/group and two prior users unchanged; now 3 users. No
password/MFA change, SQL writes, Secrets change or restart. New dedicated
`deploy/identity/litellm-users.json` allowlist and reconciler preserve this grant;
not a grant to every newly created Authentik user. 8 tests + read-only live
preflight passed. Real Vladislav browser login remains untested. Details/private
receipt location and offboarding caveats: [LiteLLM](../../applications/ai/litellm.md). Earlier
owner-only descriptions are superseded only for this reviewed UUID.

## n8n RESTORED on socrat-1 —14Nov2026, CURRENT

Owner explicitly accepted the14Nov00:15UTC backup (~12h behind CT shutdown).
n8n now runs one Ready replica on1, separate Retain PV/PVC n8n-recovery-20261114;
original worker5 volumes and n8n Secret UID/data unchanged.7workflows/10credentials/
1user,6active workflows activated; healthz200/ok, unauthenticated API401, restarts0.
PR Agent Ready1 on1 too. This restored DB is NOW AUTHORITATIVE; do NOT switch back
to worker5's older DB without fresh consistent migration of new writes from1.
Daily03:15MSK backup follows current node/claim. Exact-CronJob check succeeded;
independent archive/DB integrity and sourceNode1 verified on3.6tests+Helm lint
passed. No manual workflow execution, SQL reset, browser login or every-credential
operation claimed. CT104 stopped/onboot0, node5 cordoned, VM activation not done;
final cold-payload transfer completion still UNKNOWN due RuDesktop daily limit.
[Recovery proof and resume gates](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/socrat5-vm-migration-20261114.md).

## socrat-5 CT104 → VM105 cutover PAUSED — 14Nov2026; n8n paragraph superseded above

Owner approved the cutover, then requested operation without worker5 until the
next evening after RuDesktop exhausted its two-hour daily allowance. CT104 was
cleanly shut down and onboot disabled; retain CT/disks. VM K3s/WG startup remains
masked and authorization marker absent; final cold-payload transfer completion is
UNKNOWN. Never start CT alongside the same identities in VM. Cold vzdump verified.
PR Agent restored via GitOps to socrat-1, Running/Ready1, public HTTP200. n8n stays
at replicas0: latest accessible off-host backup is 14Nov00:15UTC, approximately
12h before shutdown; owner acceptance REQUIRED before stale-data restoration.
No PV/PVC/Node deletion, n8n Secret change, mesh reenrollment or global pruning.
[Cutover checkpoint and recovery gates](https://github.com/alchemmist/homelab/blob/2fd1179442b3c7b05c9049dfa4bbaa47bfbc3790/docs/socrat5-vm-migration-20261114.md).

## Moscow repair APPLIED and K3S restored —13Nov2026, CURRENT

Owner authorized live repair.9d7ee7d4 source + f5f6aa36 preflight JSON-index fix
applied: exact2API /32 WG AllowedIPs/boot routes, no key/interface restart; new
upstream-aware watchdog SHAce600551…496e8f installed under lock. Existing fenced
failback accepted09:57:59UTC. Current6NodesReady,4agent active/enabled, native
inactive, marker absent, modekubernetes/healthy/failures0. At315s post-return no
proxy connection errors, agent NRestarts0; actual established connection to
192.168.0.23:6443. Config verified only2AllowedIPs lines changed.
Fresh compositeVPNmode=0/K3S, BOTH runtime0/check1/off0. Argo VPN+monitoring
Synced/Healthy. Five authenticated HOME→literalMoscow→NL protocols passed65536B,
HTTP200/common checksum/NLexit: REALITY/Trojan/32083/32084/userspaceWG. Owned
fixture/tokens cleaned, originals/config preserved. Temporary escalation file and
local fixture configs/binary removed.149tests+2subtests; short stability sample,
NOT long-term/no-more-failures or full-cluster/reboot/AWG/mobile acceptance.
Prior pending-sudo/4NotReady sections below are superseded. Underlying transient
NL transport cause still unproven; do not claim routing alone explains every TLS
failure. [Applied evidence](../incidents/moscow-unplanned-fallback-20261113.md).


## Unplanned fallback repair investigation —13Nov2026, NEWEST / PENDING SUDO

Concrete Moscow defect: HOME advertised API addresses192.168.0.23/.24 currently
route to eth0 default and actual TCP6443 times out. WG APIs10.250.0.1/.3 succeed
~18–25ms.4hostvars lacked the extra /32 AllowedIPs already used by workers3/5;
our worker-return preflight missed it. This explains agent API timeouts but does
NOT prove every TLS failure/NL transport interruption. Before fallback, HOME0
could not reach NL2380 and NL lost API/leader access;0/1 continued commits/quorum.
Source prepared: exactly2API /32 additions (boot+live helper without restart/key
changes), watcher direct-upstream attribution before stopping still-listening local
worker, sanitized per-stage failure diagnostics, no stale-green health in boot
grace. New scoped moscow-watchdog-repair.yml: defaultpreflight, confirmedapply,
separateconfirmedreturn via existing failback/native rollback; no Node deletion or
NL stop.148tests+2subtests, syntax passed. NOT APPLIED: sudo -n unavailable;
previous password file deleted/value absent in current context. Await private
Ansible vars-file PATH, not chat password. Current4OS/check1/NotReady,2K3S/check1;
other5Ready. Do not report resolved or bypass current fences/credentials.
[Evidence and gate](../incidents/moscow-unplanned-fallback-20261113.md).


## Fixed Moscow chain + native readiness —13November2026, CURRENT

Owner ABANDONED HOME/direct-NL/node5 user fallback. Only clients→Moscow4→NL;
K3S primary, systemd fallback. Keep4 a worker; never retire/delete it for CPU.
Audit found stale NL native image6c7… vs live/source1628…; staged cached image,
passed isolated copied-DB/cert namespace smoke, cleanup verified, atomically
exchanged dormant root under watchdog lock, old image retained. No NL Pod/server
restart/live DB migration. Both boot fences/timers/native assets audited positive.
Native component observers installed2/4; existing exporter+sole OTel/mTLS path.
Mode9 now composite: K3S green both checks; OS amber any native; K3S amber partial
check failure; OFF only positive no-data-sockets evidence; NO DATA missing/stale/
conflicting evidence. Explore details; layout/auth/alert thresholds unchanged.
Moscow observer uses watchdog cached health+real timestamp, no extra TLS per tick.
IMPORTANT UNPLANNED EVENT08:37UTC: existing4watchdog reached4failed path checks,
stopped/fenced its agent, activated native. NOT an operator outage test. Cause
unknown; do not blame/exonerate changes or infer Kubernetes failure from TLS loss.
NL briefly NotReady then recovered without restart. Final:4present/NotReady while
fenced,5others Ready;4native/check1 and2K3S/check1; actual Mode9=1/OS. DO NOT blindly
failback to paint green; explicit return and authenticated tests need short window.
Source through8c9ee2ae;77tests+2subtests before final doc. Escalation/private fetched
config removed. [English evidence/limits](vpn-runtime-readiness-20261113.md).
Older6Ready/K3S claims below precede this automatic transition. HOME investigation
below is historical/abandoned, not authorization to add5 to user traffic.


## VPN HOME fallback investigation —13November2026: NOT YET DEPLOYED

IMPORTANT CORRECTION: earlier direct NL443 claim was wrong: HOME OUTPUT DNAT
silently sent literal NL targets via Moscow. Corrected f1163873/45841353 with
probe-only UID19091 exemption on0, exact CAS+boot receipts; ordinary traffic
unchanged. Exporter uses new direct-home-wan-v2 provenance. Actual direct probes:
NL443=0/timeouts, HOME443=1, Moscow443=1. Do NOT claim NL reachable directly from
HOME or infer all-Russia/global blocking. Existing Moscow authenticated proof valid.
Bounded direct UDP51843 diagnostic also negative; no matching datagram/response.
Files/responder cleaned; existing mesh/ports/control-plane untouched,6Ready/relay1.
HOME0→5→NL strictly pinned SSH works without Moscow, candidate native transport
but NOT user-data reserve; private443 from5 refused (ACL review needed). HOME raw
VPN public ports not yet established; router mappings require verification.
Mode9 missing/stale now NO DATA not OFF (db1263e6), positive native latch OS.
Still NL-only mode signal: composite two-axis mode/automatic HOME switching and
return NOT implemented. Need topology decision before adding5 to user path.
Temporary escalation file removed. [English evidence and gates](../incidents/vpn-home-fallback-20261113.md).


## Moscow WORKER RESTORED —13November2026, owner requirement

Owner rejects permanent removal as optimization: socrat-4 MUST remain worker.
All6nodes Ready; agent active/enabled; VPN Pod1/1, native relay inactive/fence
absent, controller kubernetes/healthy. Source30091cb7; TV4 Kubernetes Ready
restored467c7e95; mode9 and4actual queries0green; both Argo apps Synced/Healthy.
Five authenticated HOME protocols passed65536B/checksum/NLexit; owned fixture/
tokens cleaned, original config preserved, escalation file deleted. Retain
bootstrap admission taint/GOMAXPROCS1/native fallback. CPU pressure NOT solved;
no alert weakening. More CPU/RAM acceptable; do NOT retire this worker again.
Separate ingress failover via HOME0 still NOT implemented. Physical TV visual
acceptance not claimed. [English acceptance](moscow-worker-return-20261113.md).
Older native-primary and native cube4 entries below are historical/superseded.


## Historical: initial IP probe fix13Nov, direct-NL inference WITHDRAWN above

Panel926 now uses native host up/memory/root-space metrics, not removed Kubernetes
Ready4. IP cubes905/906/928 use distinct public-ip-probes, stock hostNetwork
exporter on HOME0, LAN source192.168.0.23, literal public TCP443. Verified direct
physical route via192.168.0.1/eno1; no VPN/service-alert coupling. Existing TV OTel
sidecar owns these3jobs with unchanged mTLS. Argo Synced/Healthy bb5b1e05; all
three fresh direct probes1 and actual four panel expressions0/green. Native
Grafana API model matches, all63panel geometries retained;56tests+promtool/lint.
Public NL TCP443 works directly from HOME0/1; ICMP and public2222 do not answer,
not proof of whole-IP or all-Russia blocking. TV ADB has no connected device;
physical page needs refresh, no visual acceptance claimed. See
[contract/evidence](traffic-light-direct-ip-20261113.md).


## Historical, superseded13Nov: Moscow native-primary —12November2026

Accepted migration: Kubernetes now has5Ready nodes0/1/2/3/5; Moscow4 remains a
managed network host, not a worker. Same pinned Xray/config, native-primary mode,
worker boot disabled, persistent fence retained, relay desired replicas0 in GitOps.
Five authenticated HOME protocols passed before/after handoff; temporary fixture/
tokens removed, originals preserved. All30directed inter-host ICMP/SSH paths
passed. Native DNS/management/telemetry continue; no WG/control-plane restart,
network flush or uninstall. Rollback data retained. Available RAM~544MiB versus
~350MiB earlier; CPU PSI~42% and SocratNodeResourceContention STILL firing at
WG RX4.56MB/s. No alert weakening. Public NL UDP53 timed out from Mac at closeout.
Source published through db14a58e. [Acceptance, architecture and rollback](moscow-native-primary-20261112.md).
Earlier6Ready/Pod-primary notes below are historical, not the current target.


## Alert delivery restored — 12 November,16:35UTC

Critical Alertmanager delivery failures were real HTTP503 from n8n's durable SPI
handoff, with intermittent internal DNS/EAI_AGAIN from n8n5. Pod/ServiceIP HTTP
worked. Narrow CoreDNS rollout moved replicas from1/3 to0/3, preserved2replicas
with maxUnavailable0, updated verified0/1 Addon manifest writers with CAS/hash
checks; source1474d79c. No n8n/node restart or workflow execution.18DNS checks
passed6–14ms; natural Alertmanager retries logged Notify success, including the
critical delivery alert. At16:37UTC the rule still firing due its15minute window;
no failure-counter growth over2minutes. Normal-state readback still pending.
This avoids an unhealthy DNS path; underlying UDP loss is not root-cause closed.
[Recovery, evidence and rollback limits](../incidents/alertmanager-dns-recovery-20261112.md).

## Network/DNS recovery — 12 November 2026 current closeout

All6Ready at15:08UTC. Moscow watchdog late-native transition repaired and explicit
failback accepted; Pod relay1/1, nativeoff/markerabsent, actual data-path healthy.
NS3 local host former DNS authority and all4writer records live; .xyz parent NS/glue verified.
No third general web A added; Moscow80/443 still forwards to NL. Mesh audit from
all6hosts passed30directed inter-node ICMP/SSH paths but0/1/3↔NL still depends on
Moscow;5↔NL direct WG observed. Native NB5 intermittent, viaMoscowSSH works.
Local etcd scheduled snapshots exist on all3voters (~75MB, latest09:00UTC); no
restore/off-host verification.137tests+15subtests; source/runtime matched for
DNS, relay config and watchdog. Local source commits08c4534/c60b16d/40ddc42;
no push or broad reconciliation. NL provider console remains unverified.
[Dependency map and next gates](network-dependency-audit-20261112.md),
[watchdog recovery](../incidents/moscow-relay-recovery-20261112.md),
[DNS rollout](moscow-authoritative-dns-stage-20261112.md).


## TV / Traffic Light — accepted November 11, 2026

Owner-approved scoped CSS only for the native Argo909 panel on the public TV
opt-in: padding3CSSpx, gap2CSSpx, flex redistribution. The manual w12/h1 are
preserved;49 blocks confirmed by a real screenshot and WebView measurements.
The ordinary laptop/other panels/Fully55%/font75% were not changed; do not
bring back the former w24/h2 stretching. MoscowIP928 was added on the right and
works via a fresh TCP443 probe of91.189.82.238. Code, scoped Helm, acceptance
and boundaries: [TV-CSS and its maintenance](../../applications/android-tv/README.md#maintaining-the-argo-tv-stylesheet).
This is an exception to the old "no CSS" rule for one panel only, not a global permission.

## SSH management policy — owner override 2026-11-10

Ordinary Mac aliases 0/1/2/4 now use public SSH directly (HOME WAN forwarded
2222/2223, NL .60:2222, Moscow :2222). Private workers3/5 use direct NetBird, ProxyJump none.
All six real SSH logins accepted; strict pins retained, no Mac route/DNS/VPN
changes. Do not restore the older internal-only alias policy.
[Current table](../../auth/host-access/mac-private-ssh.md).

## socrat-5 workload migration — 2026-11-11

Owner authorized PR Agent, Rancher replica and n8n migration, plus daily compressed
versioned n8n backups to socrat-3. PR Agent and n8n moved to5 without NFS. n8n
copied offline to new static Retain node5-local PV/PVC `automation/n8n-socrat5`;
legacy claim remains on1 for rollback. Storage admission gained only this named
verified-local claim exception; foreign PVC/inline NFS negative probes denied.
Daily CronJob `automation/n8n-backup`,03:15 Europe/Moscow, uses SQLite online backup,
integrity check and pinned restricted SSH to `socrat-3:/home/alchemmist/backups/n8n`.
Two test versions (~19MiB) accepted; offline archive SHA/SQLite/counts/key presence
verified. No automatic archive deletion; private storage, not at-rest encryption.
n8n 7 workflows/10 credentials/1 user/5 active preserved; healthz ok. No production
workflow manually run. **Rancher attempt failed:** native jailer needs device nodes,
`mknod` denied inside unprivileged LXC. Startup budget extension did not fix it;
rolled desired placement/probes back to0/1, no jail/security/privilege bypass.
Socrat4 untouched. [Evidence, limits, restore](../../n8n/worker5-migration-20261111.md).

## socrat-5 full headless setup — IN PROGRESS

Owner authorized general worker, not VPN transit. Account/shell/verified bottom,
SSH2222+preserved22 and metadata welcome configured; direct WG to all five peers
accepted, temporary Moscow isolation retired. K3s agent joined,6Ready;5 has dedicated
no-NFS scheduling taint (bootstrap gate retired). LXC uses native usernamespace kubelet mode and node-local
legacy netfilter after actual DNS failure/EMSGSIZE; policies not disabled.
NetBird5 ready with key-free restart; direct ordinary SSH/no jumps and password
sudo accepted. Native OTel up1/uname and Loki329/10min counts accepted. Direct
peers0/1/2/3 remain reachable during scoped Moscow WG failure. Own fixtures cleaned.
**Owner-approved no-NFS profile now accepted:** bootstrap gate replaced with
`homelab.io/no-nfs=true:NoSchedule`, label nfs=false; explicit toleration required.
Native owned admission policy rejects remote/unclassified persistent volumes
for5, except verified local NetBird identity PVC and the explicitly migrated node5-local
n8n PVC (11 November; see above). No existing NFS PV/RBAC changes.
NetworkPolicy cause/fix: missing existing NetBird/VXLAN mark guard on new5;
installed role, now included in worker play and required/reapplied before every
agent start. Real deny/allow and same-/cross-node wrong-label tests passed without
network/K3s restart or policy weakening. Nonroot scheduler-selected Job with
emptyDir/DNS/HTTP passed. Owned fixtures removed,6Ready, NetBird Argo Healthy,
direct SSH accepted. Root UID map remains unprivileged; no VM needed for the
accepted restricted profile.30Mbit Proxmox cap, physical reboot/HA/NAT rebinding
remain unverified. Do not replay earlier failed enrollment or bootstrap admission.
[Current setup and remaining gates](socrat-5-worker-20261110.md).

## Historical socrat-5 bootstrap — superseded by the worker setup above

The owner provided a NATed Debian13 LXC, original name testing-class; WG
create/delete succeeded, SSH22 root key-only. The new agreed identifier is
**socrat-5**, mesh **10.250.0.41/32**, peer only Moscow.40. On Moscow,
source-scoped pre-DNAT isolation+boot dependency and one persistent/runtime WG
peer were accepted without a restart; the old peers and the healthy VPN relay
are preserved. **The owner started WG: handshake/ping accepted; native SSH root
via an independently pinned ED25519 accepted, Ansible pipelining works. One
negative TCP443 probe from .41 to Moscow.40 got a timeout. The full
mesh/failure/isolation matrix and K3s/LXC suitability are NOT accepted.**
[Runbook, source, fingerprint and pending gates](socrat-5-bootstrap-20261110.md).
The historical bootstrap is complete and superseded:5 is already in Socrat/K3s.
Do not replay the one-time admission; for5 ordinary scheduling requires the
no-NFS toleration and the storage admission guard.

## Session close: RF/NL split deferred by the owner

**November 10: the owner decided to keep the working scheme and not to deploy
the server split.** VPN traffic still goes Moscow → NL → Internet; the existing
Happ bypass is preserved. Read-only panel settings: routing/onadd
`Alchemmist VPN`, GlobalProxy=true, 49 DirectSites, DirectIp/ProxySites/ProxyIp
empty; per-phone activity was not checked. This is not a server-side GeoIP
split. The research is a reference, **not a pending implementation and not
permission to move VPN termination to Moscow**.
[Research and alternatives](../../research/vpn-split-routing-research-20261110.md).

At session close a fresh read-only check on Moscow: exactly
`vpn-transit-655857b776-9mt9v` was SANDBOX_READY; watchdog kubernetes/healthy,
data_path_healthy=true, failures=0, agent_active=true, native_active=false,
fallback_marker=false. The user.json config matches the Git contents: tunnel
TCP80/443/32053/32083/32084 and UDP443/32085/32086 →10.250.0.2, freedom
sendThrough10.250.0.40. This is a local status/routine TLS check of the path,
**not a new full verification of clients, etcd/WAL/the whole cluster, or DR**.
No activate/failback/restart was performed.

[How the Pod is arranged, the Xray/3x-ui boundaries and ownership](vpn-mesh-runtime-20261110.md#what-the-pod-actually-does).
Public wiki: [VPN](../../../wiki/content/network/vpn.md). Secrets and recovery
receipts stay outside Git; do not replay the preparatory/migration apply.


## Current transport — November 10, 2026 (supersedes the former separate WG)

The Moscow user relay is now the **Pod `vpn-transit` on socrat-4** under Argo;
on a real failure, an independent fenced systemd fallback. Both use the same
Xray and config. Shared `wg-socrat`: Moscow10.250.0.40→NL10.250.0.2; the
separate `wg-vpn-transit` is stopped/disabled on both nodes, keys/configs
archived. Management51832UDP/51840TCP remains a separate systemd-relay,
independent of the Pod. DNS: .40:53→.2:5354; the old dnsmasq .2:53 untouched.
Only machine.40 is excluded from the old private-web443 DNAT; human/admin ACLs
were not widened. Trojan admits only mesh.40/32 and the exact health-loopback
127.0.0.1/32.

A real timer automatically restored the native relay after stopping only the
Moscow worker-agent and its relay container; the ordinary failback then
returned the Pod. All five HOME profiles were accepted in Pod/native/fallback
and **after the removal of the separate WG**;17 clients/91 bindings/
subscriptions84URI/77JSON/keys preserved, fixture cleanup confirmed. Cluster:
3 healthy voters/hashKV equal revision17514049,5Ready/noMemoryPressure.
134 tests+14 subtests; the new private archives2/4 off-host SHA verified.
This is not a zero-downtime rollout: the TIME_WAIT guard, management source
IP and Pod bind-capability were fixed; do not hide errors/short unavailability
and do not attribute the native-fallback probe results to the first failed
Pod. [Details and operations](vpn-mesh-runtime-20261110.md).
API loss with the relay working causes no switchover; native is sticky until
an explicit failback. Mobile/AWG/full DR/reboot/HA are not proven. The
subscription/public entrance are as before; Mac/Tunnelblick/default routes
unchanged. Do not replay the preparatory apply.


Updated **November 10, 2026**: the production VPN Pod/native and the shared
mesh are accepted; the other sections keep their dates. This is not a new full
live verification of the cluster. Start from the [reference map](../../README.md).
Old dated journals are evidence of their stage, not requests to repeat a
migration and not a replacement for current manifests/live state.

## Network and access

**NetBird is the main user access into the internal Socrat network.**
Do not offer people a manual "socrat-wg" profile as ordinary onboarding.

| Layer | Current contract |
| --- | --- |
| NetBird | Personal Authentik/MFA, separately agreed JWTgroups/device policies |
| Administrator routes | Only the four node addresses `/32`, not the whole LAN/pod/service CIDR and not an exit node |
| Nodes 0 / 1 / 2 / 3 | `10.250.0.1` / `.3` / `.2` / `.5`; SSH `2222`, pinned host keys |
| Inter-node network | The real `wg-socrat` interface preserved: NetBird human ingress did not replace it |
| Recovery | The owner's independent standalone WireGuard, usually off; not the ordinary entry path |
| Work VPN on Mac | Tunnelblick mandatory; do not disable it or change DNS/routes for the homelab |
| Public HTTPS | HOME `109.173.40.247`, VPS `109.120.141.60`; ordinary DNS/TLS without Mac overrides |

NetBird on the Mac has DNS off; only the four agreed routes are selected.
Setup keys are not used for people. Automatic user/device approval is off, but
device ownership and real permissions are checked. A cold start without
management failed earlier: do not promise HA and do not remove the recovery WG.

SSH transport, public key/Linux account, sudo, Kubernetes RBAC and the app
role are **independent permissions**. Public HTTPS entrances do not imply
public SSH. Do not delete known_hosts, add public fallback/ProxyJump, or
disable TLS. Do not publish keys/passwords/QR codes/subscriptions/activation URLs.

Procedures: [network](../../network/README.md), [NetBird and onboarding](../../network/netbird/README.md),
[SSH without sudo](../../auth/host-access/ssh-user.md), [Linux/RBAC](../../auth/host-access/identity-host-access.md),
[public DNS](../../network/public-entry/public-dns.md).

## Current: production VPN via Moscow, November 9, 2026

**Clients/HOME → Moscow91.189.82.238 → NL109.120.141.60**. The subscription
URL `vpn.alchemmist.xyz` is unchanged; refresh the existing subscription, not
the account/keys. All three DNS writers publish the static Moscow VPN A record
without an NL fail-open. Native Hosts7/7 updated:17 identities/91 bindings
preserved,32063 disabled. Subscriptions of all 17 clients: 84 URI/77 JSON,
ordinary DNS/valid TLS, and no old NL endpoint. After restoration three
VLESS/REALITY, Trojan and WG were verified from HOME: 200/65536B/control
hash, with the separate HTTPS exit-check=NL. UDP32…8192B through the real
encrypted inter-server channel was also verified; this is not authenticated
AWG/mobile.

HOME0/3 management WG and HOME1 pinned-TLS/GOST go through Moscow; the known
NL DNS/HTTPS/VPN flows on HOME0/1/3 are redirected by a scoped persistent nft
DNAT. Not a global exit node; Mac/default routes/DNS settings were not changed.
Private DNS: Moscow10.250.0.40:53→NL10.251.4.2:53. NS1 HOME and NS2/glue NL
preserved. NL WAN raw VPN is closed; only the Trojan HTTP path on shared443
admits the Moscow private10.251.4.1/32 and the exact loopback127.0.0.1/32 for
the routine health check. Public403/private101, spoofedXFF does not help;
portal200/LMS303/Argo200 preserved. The same gate is installed/verified in the
native Caddy fallback.

**Do not hide the incident:** the initial ACL missed the local health check and
caused a watchdog fallback/stop of the NL K3s. Fixed with a loopback exception;
checks and the watchdog were not disabled. The ordinary failback of the
original member without reset/replacement; the 160MB Raft catch-up took
3m45s, the bounded start timeout raised 180→600s. After restoration:
3 healthy voters/common leader/hashKV equal (revision17449598),
5Ready/noMemoryPressure, all five transports and17 subscriptions re-accepted,
watchdog healthy/fallback off.

Backups of the five nodes plus a post-recovery supplement — private/off-host/
SHA verified; history/old recovery receipts preserved. 126 tests+14 subtests
passed — an acceptance snapshot, not a continuous health check.
Mobile/Happ interactive, authenticated AWG, full DR/chaos/reboot and
preservation of end-user IP enforcement are not proven. Do not promise
HA/TSPU immunity. Details and custody: [production runbook](vpn-production-cutover-20261109.md).
Historical staging: [Moscow bootstrap](moscow-vpn-transit-20261109.md).
Do not re-execute migration/prepare/apply: fresh preimage/CAS, uncertain→investigate.

## Historical VPN snapshot of November 8 (superseded)



Since November 8 — only configuration of the existing socrat-2, **without
buying a VPS/IP**. A fresh audit and a private WAL-aware backup were done.
Only ACCEPT backend counters were installed, not blocks. REALITY32053 fixed
via the usual API: Yahoo→Yahoo; the fallback TLS1.3/H2 and synthetic64KiB
passed before/after. Temporary machine credentials and fixtures deleted, the
former tokens/users/settings preserved. Plaintext32063 and the raw backends
are not closed yet; all7 plaintext connections already have an encrypted
alternative, but device/subscription acceptance is not proven. `x-ui
-getApiToken` rotates the token, it does not extract it; do not run it just to
read. Do not switch off the old client profiles and do not promise an
IP/ASN-ban bypass.
[Current scope, research, tools and gates](../../network/vpn-egress/vpn-hardening.md).

## Identities and authorization

Start from [the current identity state](../../auth/authentik/operations/identity-current-state.md), then
[operations](../../auth/authentik/operations/identity-operations.md) and [the integration map](../../auth/authentik/integrations/identity-integrations.md).

- Owner — `alchemmist`, the only person in `homelab-owner`.
- Tim: **login `antropophag`**, a new native Authentik identity after the
  agreed recreation; the UUID is pinned in the account mappings. Display name
  Tim and Linux `tim` are not the IdP login. On the read-only check the
  password was not yet set; no MFA/first login. Create user does not trigger
  an automatic password set. The old separate activation flow was deleted, the
  link revoked; SMTP invitation/recovery are not configured.
- Native OIDC: Grafana, Harbor, Rancher, Open WebUI, Wiki, LiteLLM, and Argo
  CD separately. Admission through the IdP does not grant native admin.
  Verify roles and exact subject links by the sources, not by email or a
  similar name.
- n8n/3x-ui, Kuma admin/Syncthing — only the service's ordinary login; the
  external Authentik proxy gates were removed. This is not universal account
  SSO. Umami for Tim is **suspended** until native OIDC (#85).
- **Observer accepted November 8:** Rancher, Grafana, Wiki, Argo CD. Danila
  was added to `homelab-observer`, the erroneous `authentik Read-only` removed,
  the agreed NetBird preserved; no password/MFA or personal native app/RBAC
  records were created. For the ordinary next person, an IdP group and native
  SSO/JIT suffice. The existing owner/editor/direct grants are additive; the
  observer does not downgrade them.
- Revocation was verified on a synthetic identity: old cookies/the valid
  Rancher bearer, Wiki MCP and a new login without the group; automatic native
  cache remove/re-add. The worker creates no users/roles; its availability is
  watched by Prometheus alerts. Do not promise instant logout of all
  OAuth/JWT. **Harbor is closed for the observer**: the native CLI cache did
  not pass revocation, follow-up #134. Do not revive Guest grants from the old
  readiness receipt. [Boundaries and evidence](../../auth/roles/observer/native-observer.md).
- Machine APIs, robots, MCP, agents, webhooks keep their separate credentials;
  they must not be moved to browser MFA redirects.
- Grafana anonymous org access is off. The exception is only the explicitly
  shared `socrat-traffic-light`. Wiki read is public, writes are native
  OIDC/role, MCP is bearer.

## SPI: the full service in a separate repository — November 9, 2026

The canonical **frontend + backend** code now lives in
[`alchemmist/spi-triage`](https://github.com/alchemmist/spi-triage), not just
the UI. The old `spi-queue-ui` is the former name of the same repository; a
separate frontend scheme was a mistake and removed from Git. One image/release,
the existing Argo `spi-triage`; the chart and cluster values stay in the
homelab. CI42585299451: 295 tests in the native image without skips/network at
1CPU/384Mi, the release image built. **Publish skipped**, not a release:
`PUBLISH_ENABLED=false`; native cluster access/Harbor remain blockers.
`bundleEnabled=false`: 20 resources render identically to before; the old
code/UI ConfigMap copies are frozen until a safe activation, this is not a
second development source. **Production has not been switched to the new
bundle yet.** Do not claim live UID/readiness, queue counts, or browser
acceptance from CI/render. The owner canceled the backup prerequisite for
this extraction/releases but did not permit deleting archives, killing paid
work, or resetting budgets/leases. A natural drain and a protected production
review are needed, not a new backup blocker. Full boundaries/checks/next
steps: [SPI](../../applications/spi/spi-incident-triage.md#current-source-extraction--9-november-2026).

## Deploy and sources

Permanent changes are made in Ansible/Helm/Git. Workloads are Argo CD,
`root → deploy/argocd/apps`, project `default`. Fleet GitRepo/bundles retired;
the presence of Rancher Fleet controllers does not mean a return to Fleet
deployment.

For connected applications: build/test → immutable Harbor image →
`alchemmist/deploy-to-socrat@v1` → tag/digest in homelab main → Argo
reconciliation → readiness and a functional check. An image push or a commit is
not a deployment. Check the state of `automated.enabled`, hooks and the
specific Application; do not do a blanket sync/prune, `helm upgrade`, or a
manual image patch to bypass GitOps.

The public ingress/policy belongs to **its own application**. The aggregate
`public-web-entry` is removed; do not restore it. Grafana now has the
Application `grafana`, the chart `charts/grafana` and
`deploy/platform/grafana/public-entry`. Do not look for its current owner in
the old `kube-prometheus-stack` app.

Monitoring is split into `grafana`, `prometheus`, `alertmanager`,
`prometheus-operator`, `node-exporter`, `kube-state-metrics`, `loki`, `tempo`,
`pyroscope`; dashboards/rules/probes are the separate `monitoring-k3s`. The
handoff is closed: the old `kube-prometheus-stack`, `prometheus-stack`,
`otel-backends`, `profiling` were removed without cascade deletion. Auto-sync
is enabled on the current owners. At the close of the first stage 103 resource
UIDs were preserved; at the final split of the Prometheus components all 77
resources of that subset were re-verified, 8 runtime Pods without restart, 4
PVCs and the UIDs/contents of the 3 target Secrets. The unused shared
ConfigMap was deleted separately by UID. Do not repeat the retirement and do
not bring back the old owners. The final checkpoint is `0bb4e31`; 104 profile
tests and 24 subtests, public regression 134/134. These are migration-close
results, not a substitute for a new live check. The separate Prometheus WAL
problem remains; the blog digest failure was fixed by the parallel release
`f485c74` (blog Synced/Healthy again). This is **not** a promise of WAL
integrity or whole-cluster health. Map/acceptance and boundaries:
[deploy](../../platform/delivery/cluster-deploy.md),
[observability](../../observability/monitoring/observability-current.md),
[first closeout](../../observability/monitoring/monitoring-service-split.md),
[final split of the Prometheus components](../../observability/monitoring/prometheus-service-split.md).

## Topology and data

- The last accepted native etcd check: the original voters **0/1/2**, quorum
  two; members `socrat-0-36692c46`, `socrat-1-2398a245`, `socrat-2-eb4ac34e`.
  Do not use the former record "0/2/3, node1 without a vote" as the current
  topology.
- socrat-0: home/RTX3090, vLLM/LLM, Authentik/PG, Wiki PVC, Kuma MariaDB and
  NFS. On the check the Prometheus pod is also on socrat-0; do not infer
  placement from the app name.
- socrat-1: Grafana, Loki/Tempo/Pyroscope and some of the checked applications.
- socrat-2: VPS/3x-ui/edge; img-proxy is pinned exactly here (`b3ad6e2`).
- socrat-3: the external control-plane/etcd node and the user desktop.
- The two public IPs do not replicate the backend, GPU, SQLite/PVC or
  PostgreSQL. Singletons and retained PVCs are not HA/verified off-node DR.

Verify scheduler/placement before work; the old offload tables are not the
current truth. Resource budgets: `ansible/vars/container-resources.yml`, the
native admission policy; requests do not reserve physical memory, and the sum
of limits does not prove N−1.

## Monitoring, the bot and the TV

The Collector is the sole scraper; Prometheus accepts OTLP, Loki/Tempo run in
K8s. Dashboards/rules/probes are in `charts/monitoring-k3s`; Grafana
datasource/provisioning is in its current chart. English titles/descriptions;
do not hide telemetry gaps and do not turn missing data into a healthy zero.
Reading metrics goes through the read-only Grafana MCP/API; the browser is for
visual verification.

SPI triage uses a durable queue, read-only evidence and a scoped GitHub App;
it does not get the right to automatically fix infrastructure or close
incidents. [Bot](../../socrat-bot/operations.md), [SPI](../../applications/spi/spi-incident-triage.md), [n8n](../../n8n/n8n-workflows.md).
A manual 20→10 escalation is not a severity change and promises no SLA.

The TV uses the public traffic-light URL of the canonical Grafana, without the
internal VPN. The `xiaomi-tv` profile/peer is revoked; `alchemmist-tv` for
YouTube is kept separately. Do not wipe the WireGuard app data. Fully55%/
font75%, injectJsCode empty; the current TV layout is in Git, do not replay old
panel coordinates. A physical remote/cold boot are not considered re-verified
by a single screenshot: [TV](../../applications/android-tv/README.md).

## Safe working order

1. Fresh status/fetch and comparison of the resource's owner, version, UID and
   real placement.
2. Read-only audit; explicit scope, private backup, fresh preconditions/lock/CAS.
3. Declarative change and profile tests/render/syntax checks.
4. Only the agreed targeted application; an uncertain write → stop/investigate,
   not a blind retry. No global firewall/DNS/VPN/K3s/DB restarts along the way.
5. Separately prove readiness, native permissions, negative cases and the real
   user steps.

Do not touch unrelated worktrees/Playwright profiles. No stash/reset/force-push.
For Ansible the single `inventory/hosts.yml`, the four `Socrat` nodes; for a
subset an explicit `--limit`. App/browser MFA does not give the right to take
the owner kubeconfig. Local `/tmp` artifacts are not a permanent deployment
dependency.

This update is documentation with a read-only audit, not a repeated migration,
not browser acceptance, not a completed first human login, and not a green
overall suite.


## MCP in the repository

Agent entrypoint — `AGENTS.md`, settings — `.pi/mcp.json` (no secrets in Git).
Official connections and the full audit/limitations:
[official-mcp.md](../../platform/agent-access/official-mcp.md).
The n8n MCP, after a local token update, was verified (`initialize`/`tools/list`)
and enabled on the Mac: workflow search/reading, without execution. The token
lives only in a private 0600 file, not in Git. In the committed config n8n is
still disabled; other machines are not configured automatically. Umami remains
optional and waits for an authorized analytics key; do not bypass this via
reset/DB. No new mandatory MCP is needed on the cluster.


VPN83 latest owner clarification: users will refresh subscriptions themselves.
Native32063 excludeFromSub=true applied, enabled=true retained for cached clients.
All16 URI+JSON subscriptions verified public/backend before/after: exactly7 plaintext
links removed (78 URI entries remain), unrelated profiles/keys/URLs preserved.
Server publication migration done, not device refresh/legacy retirement. No device
remote-control prerequisite for this phase; wait for owner refresh confirmation
before closing32063. Temporary tokens removed; see docs/network/vpn-egress/vpn-hardening.md.


VPN83 latest: raw public eth0 TCP12096/32087 rejected by a dedicated persistent
exact-owned guard; external resets+TLS443 and all16 URI/JSON subscriptions verified.
Own Trojan64KiB before/after; no rule replay after nft1.0.6 readback correction.
Real socrat-0 HOME FIXED WAN now passes own REALITY32053+TrojanTLS44364KiB each;
expected home source, not overlay; routes/resolver unchanged, all probe credentials
cleaned, four nodes Ready.71 tests+6 subtests. Mobile/reboot not tested. Legacy32063
still excluded+enabled pending actual refresh confirmation; WATCHDOG CONFIG STILL
REQUIRES IT, so no blind API disable (would false-fail/fence). Coordinated watchdog
source/live config+monitoring update is required before retirement. See VPN wiki.


VPN83 latest supersedes previous retirement gate: OWNER APPROVED old-client
DISCONNECT.32063 now disabled+excluded, no listener/external TCP refused. Source/live
watchdog dependencies+collector updated under existing lock, timer resumed, recovery
healthy/not inhibited. All16 URI/JSON subscriptions preserved; users refresh SAME
URL/select encrypted profile, keys unchanged. Actual HOME WAN REALITY+Trojan64KiB
repeated after cutover, passed; no global network change, all temp keys/clients clean.
133 tests+8 subtests scoped. Server move complete, do not re-enable32063. Mobile,
reboot/DR and future-IP-ban immunity not claimed. See authoritative VPN wiki latest.


VPN active incident19:07–19:45UTC supersedes availability assumptions: owner says all
phone profiles now fail on mobile too. New literal-VPS TCP timed out home+workstation,
internal health/4nodes/auth fields intact. Independent GermanyTCP443 succeeded10ms:
regional/source filtering or routing suspected, not proven TSPU. vpn hostname DNS
currently HOME IP (TLSworks), not VPS; earlier Trojan hostname probe exact path was
not recorded, do not claim literalVPS443 from it. Paired header diagnosis unavailable
home tcpdump missing; no matched packet attribution. No repair/IP change performed.
Don't use HOME as VPN fallback without explicit risk consent or remove old IP before
safe parallel replacement. See VPN wiki/runbook incident section; future ban immunity
never established.


Observer alert active20:02–20:24: exact cause identified read-only. CoreDNS onVPS
returns Authentik hostname→VPS109.120.141.97; home CoreDNS→HOME109.173.40.247,
cluster VIP alternates. Actual worker socket SYN_SENT/retrans toVPS443, notKubeAPI.
VPS authoritative refresh loopback probes see home=False/vps=True and publishVPS
while home authority publishesHOME; provider upstreams inherit that split, not
proven stale/poisoned DNS. Membership token valid; groups/users HTTP200 through
working path; verified internalTraefik443 Host/SNI endpoint works. No repair yet.
Proposed scoped internal auth-name DNS mapping with fresh approval/preimages,
no globalDNS/node restarts/RBAC broadening/token rotation. Historical observer
acceptance != current revocation bound. See observer acceptance incident appendix.


Observer reconciliation DNS FIX ACCEPTED20:46UTC: auth hostname internal-only now
maps private HA VIP192.168.0.250 via scoped coredns-custom key. InitialServiceIP
attempt failed worker network-policy acceptance; own key corrected under fresh
CAS, NO NetworkPolicy widening. Both CoreDNS replicas+VIP agree; natural successes
20:44/45/46, Prometheus no pending/firing, freshness18s. Private receipt at
/var/lib/homelab-observer-rollout/observer-internal-dns-vip-20261108 on socrat-0.
Source scripts/observer-internal-dns.py, runbook deploy/identity/authentik-internal-dns.md.
No tokens/RBAC/publicDNS/VPN changes/restarts. PublicVPN incident NOT repaired by this.


Cheap resilience phase1 accepted21:23UTC, source219eddf: observer CronJob now runs
safe diagnostics wrapper; original controller/Wiki bytes and all policy/credentials
unchanged, no Wiki Recreate rollout. Argo rancher Synced/Healthy, three new natural
jobs21:21/22/23 succeeded; no freshness alert,32s freshness. Private preimages/proofs
socrat-0:/var/lib/homelab-observer-rollout/resilience-phase1-20261108/. New scripts
public-entry-health.py (on-demand credential-free TLS+OIDC backend probe; self/
hairpin not external proof) and public-entry-failover-plan.py (OFFLINE ONLY, always
ready_to_publish=false, no renderer/zone changes).93tests+195subtests. See docs/
network/entry-resilience-phase1-20261108.md for gates/partial results.
NEW21:15 degradation: VPS private10.250.0.2:2222/443 times out also FROM HOME,
socrat-2 ReadyUnknown, other three Ready. VPS observation launch failed before
execution; no fallback/relaunch/route repair or writes onVPS. Owner asked whether
IP/power changed. Do NOT reuse earlier4Ready/internalVPS green as current evidence.
Public VPN/network incident unresolved; new shared DNS publisher NOT deployed.


## VPS migration recovery — 2026-11-09, fresh acceptance

This supersedes the prior unreachable/ReadyUnknown observation, not its history.
Owner rebooted socrat-2; persistent NEW=109.120.141.60/24, gateway109.120.141.1.
All four nodes Ready; watchdog Kubernetes healthy=true; native fallback inactive.
Management uses owner-authorized direct NEW:2222 with pinned key and /usr/bin/ssh;
old controller wrapper is not private-only evidence and must not be reused blindly.
Do not further alter Mac WireGuard; corporate Tunnelblick/routes/DNS preserved.

Seven stale panel host addresses migrated via native API only, with uncertain-call
readback/reconciliation and no replay.16 identities/85 bindings, credentials,
quotas and disabled legacy32063 preserved; temporary admin tokens removed.
All16 URI subscriptions(78 entries) and JSON(72) match backend/public TLS pinned
NEW, zero OLD. Own temporary HOME-WAN identity authenticated REALITY and
TrojanTLS to literal NEW with HTTP200/65536 bytes each; no overlay/global proxy,
fixture removed. This is NOT mobile/operator acceptance or filtering attribution.

Source d8a5e54 merged normally with upstream SPI extraction and pushed as0642a36;
bot/netbird/traefik-edge/spi-triage naturally Synced/Healthy at that revision.
No blanket sync/prune. Bot runtime webhook env and Telegram destination NEW;
queue2 ->0, existing machine secret/URL/allowed updates retained, no duplicate
mailing command sent. Recipient-level mailing completion remains unproven.
REG.RU accepted ns2-only glue change; **both x.nic.xyz/y.nic.xyz now publish NEW**,
ns1=109.173.40.247 and both NS names unchanged; cached old glue can outlive this.
Public NEW UDP53 authoritative answer and STUN Binding verified.

Still separate: owner phone refresh/connectivity; mailing recipient confirmation;
RustFS manual-sync auth-egress /32 runtime (source changed, app still old revision);
Collector delivery, off-host DR and workstation NetBird LoginFailed. Public
backend eth0 TCP12096/32087 denials preserved (external refused;443 open), priority-6.
NetBird added one nb-host-only accept to that accept-policy chain: read-only proof
shows no public-rule change/no-op semantics; installed exact-table validator stops
on the extra rule, so do not blindly run ensure/rewrite the table. No firewall edits.
Runbook/evidence index: docs/records/handoffs/vps-ip-migration-20261108.md. Focused166tests+21subtests.


2026-11-09 10:50UTC correction: owner's Traffic Light report exposed frozen native
Collector scrape target OLD despite chart/ServiceMonitor NEW and Argo Synced.
One-target CAS + validated projected config, then existing exact-container graceful
activation on socrat-0. Same pod/volumes and Prometheus/Thanos/reloader IDs; all Ready.
Fresh NEW:443 probe_success1; actual live socrat-traffic-light panel906 expression0
(verified live mapping OK/green); old alert naturally gone, no silencing/deletion.
Native VPS-probe Collector delivery gate now passed. Other telemetry/DR gates
remain separate. Evidence: docs/records/handoffs/vps-ip-migration-20261108.md, private socrat-0
/var/lib/homelab-observer-rollout/traffic-light-vps-ip-20261109/.

### Recovery continuation 2026-11-09 13:54UTC

- `docs/records/incidents/cluster-recovery-20261109.md` now has power timeline, queue preservation and
  exact WAL bit-repair receipts.00001786 repaired13:34 **without restart/truncate**:
  native6409 records valid, all11716 affected samples exact-match independent raw
  Thanos; original/candidate also off-host. **Next native checkpoint pending**;
  retain no-restart/no-silence gate until subsequent-segment/native acceptance.
- Effective vLLM kubelet/allocated request10Gi same process; observer13:48 natural
  success, critical cleared. Four safety rules live; rule-engine evaluation remains
  to verify. Node3 queue draining25→9MB but HDD I/O warning not yet fixed; keep fsync.
- fwupd metadata-only service recovered naturally. Three terminal failed Job
  objects retained with evidence; current native replacements successful. Do not
  erase/relable failures just to clear warning. Detailed historical cause pending.

14:40 update: native safety engine all4 health=ok/inactive, fresh voters3. Node3
queues0 and Loki delivery fresh;1s filelog poll + infinite receiver retries applied
only there (consistent backup, fsync retained),5m I/O6.9% and contention naturally
cleared. Fresh etcd common-revision hash agreement and post-recovery snapshot/current
panel online backup off-host SHA verified. Guard validator compatibility repaired
without any nft write. Original16/85 unchanged; current17/91 has1 external addition,
not attributed/deleted. Only3 old failed Jobs + historical compaction alert firing;
**next normal WAL checkpoint still pending**, no restart/silence shortcut.

### Latest acceptance 2026-11-09 15:15UTC (supersedes pending WAL notes)

Normal native WAL checkpoint **1786→2388** succeeded15:10 after9m54s; same Pod/all
container IDs, no new failure in read-only watch, no forced restart/truncate/replay.
All4 nodes Ready/no active nonready Pods; actual TLS LMS303/Umami heartbeat200;
observer/SPI/Wiki/Thanos natural jobs successful. I/O5m5.4%, warning cleared.
Only3 old terminal failed Jobs (no TTL) and historical3h compaction warning remain;
no masking/reset/delete. Full receipts and explicit remaining physical-power,
unknown old hashKV/bit-flip, DR/NetBird/mobile/site-HA limits in recovery runbook.

### Moscow staging 2026-11-09 — five nodes, production VPN cutover still pending

`socrat-4` is a constrained **agent-only** worker at mesh `10.250.0.40`, public
`91.189.82.238`, standard owner SSH2222/zsh/welcome. Explicit TOFU pin accepted;
no console blocker. All5 Ready/MemoryPressure=False; bootstrap NoSchedule remains,
no new ordinary workloads/storage. Mac's four approved management routes unchanged.
New scoped native telemetry is functional: fresh Grafana/Thanos node_uname_info and
count-only Loki104 records/5m. Existing CA/leaves and historical data untouched.

Independent host Xray relays fixed ports through separate encrypted Moscow↔NL
`10.251.4.1/.2` link. Actual HOME→**91.189.82.238**→NL authenticated **REALITY,
Trojan and WireGuard/UDP** each passed HTTP200/65536B/hash, separately proving exit
**109.120.141.60**. Own expiring fixture/tokens removed; original config preserved.
**No subscription/DNS or production HOME→NL route switch yet**; old VPN remains.
No mobile/Happ, AmneziaWG, comprehensive MTU/failure or complete transit claim.
Next authorized steps and private evidence/replay rules:
[dated staging runbook](moscow-vpn-transit-20261109.md). No new approval needed.


### Production VPN cutover 2026-11-09 (supersedes staging-only boundary)

Native Hosts7/7 and all three DNS writers now publish **Moscow91.189.82.238** for
VPN; URL/domain unchanged,17 identities/91 bindings preserved,32063 disabled.
Normal-DNS strict-TLS subscriptions84 URI/77 JSON match backend with no old NL IP.
Post-fence HOME authenticated Yahoo/Sony REALITY, AMDgRPC, Trojan and WG each pass
HTTP200/65536B/hash and exitNL109.120.141.60. Actual protected cross-host UDP
32/1200/1420/1472/8192B round trips passed default settings; temporary fixtures gone.
HOME0/3 WG and HOME1 pinned-TLS/GOST management now transit Moscow. Known public
NL HTTPS/DNS/VPN flows also use scoped persistent HOME DNAT (not default routes).
DNS uses private Moscow→private NL former DNS authority listener; one scoped NL former DNS authority restart,
public listener preserved. Raw NL WAN VPN ports fenced;12096/32087 still closed.
Final shared443 Trojan-path allowlist **accepted**: public403/private101 with
spoofedXFF rejected; exact loopback127.0.0.1/32 retains real watchdog WS health.
Initial private-only ACL accidentally denied that probe and triggered native
fallback/K3s fencing on NL. Resolved transparently: unchanged health/hash checks,
native failback of original member, start bound180→600s after measured160MB Raft
catch-up>180s. No reset/member replacement. After recovery:3 healthy voters/hashKV
equal at common revision17449598,5Ready/noMemoryPressure, all five HOME transports
and17 normal-DNS subscriptions retested; enabled watchdoghealthy/no fallback.
Same source gate also installed/validated in native Caddy; see incident details.
Fresh native3-voter/common-leader/hashKV agreement and5Ready/noMemoryPressure;
all5 canonical metrics fresh. Five private native archives off-host SHA verified.
Details, replay/custody and honest mobile/AWG/source-IP/HA limits:
[production cutover](vpn-production-cutover-20261109.md).

TV11November owner correction: latest service-diverse dashboard supersedes AI-heavy
free-space fill. Only own930–935 revised: purpleRustFS RX/TX, tealHarborregistry RX/TX,
compactpinkAIqueue+TTFTp95/15m, LMS/n8nbackupages (HTTPworst3removed by owner).
62panels, original57/Argo909CSS/VPN/share
unchanged. ActualfinalTVfit checked afterdebugfalse cleanup/Fully-onlyrestart;
49Argo fills physicallycounted. No nativeRustFS/Harbor business scrape: networkbytes
are NOT object/pullpush counts; no exporter/backend/CSS changes. Fullsemantics,
currentpositions and60focusedtest acceptance: docs/applications/android-tv/README.md latestsection.

LatestTV cascadefooter11November supersedes the two-wide-backup arrangement:
934/935 noww2,h2 atx12/14,y18;936x16,w8,h2 addsfour goldfigures (cascadeJobage,
rawdownsampletodo, haltedcount only3freshstages, append samples/s5m).63panels;AI,
RustFS/Harborh4+curves/VPN/Argo/share andother60existingpanels exact unchanged.
Trialh3 hidnativecurves, so packed WIDTHinstead, no newCSS. No data gray, not0.
ActualfinalTVfit checked afterdebugfalse cleanup/Fully-onlyrestart;49Argofills,
61focusedtests, onlydashboardCM render. No pipeline/Job/retention change orDRclaim.
Details/evidence: android-tv.md latestMetricscascadefooter section.

### Eight-warning review and n8n backup repair — 2026-11-13

Current audit: six KubeJobFailed (one n8n backup, four historical SPI/wiki broker,
one historical Thanos cascade), two Moscow cloud-init service failures from Nov9.
Broker/cascade fresh scheduled successes confirmed; exact historical transport
causes remain bounded. CPU contention warning not firing in this snapshot, not
proof of permanent capacity resolution. No alert silences/history weakening,
failed-Job deletion or cloud-init reset/replay.

`983223f0` fixes n8n backup hashing: live SQLite526041088B exceeded safe full-file
allocation under512Mi container limit; now64KiB streaming SHA, same online backup,
integrity, key and pinned receiver.37tests passed including528Mi synthetic hash.
Argo Synced/source ConfigMap exact. One exact-template operational backup Job
`n8n-backup-stream-20261113-1552` succeeded15:51:32UTC; socrat3 archive SHA sidecar,
manifest DB hash, offline SQLite integrity and key presence independently verified;
private extracted copy removed. Existing n8n Pod not restarted,6Ready. Not full DR.
Next scheduled backup remains unverified; manual success does not clear old failed
Jobs or advance CronJob status. Moscow root-only bootcmd/log review still blocked
by unavailable sudo; no password retained. Details and eight-series disposition:
[active alert review](active-alert-review-20261113.md).

### Moscow cloud-init / HOME0 page-fault repair — 2026-11-14

Supersedes root-access blocker in the prior eight-warning review. Owner supplied
sudo for scoped repair; no credential file retained. Cloud-init failure was
provider bootcmd recreating/reformatting/re-enabling already-active `/swap.img`.
Guarded override bootcmd=[] leaves fstab/systemd ownership; only corrected module
validated exit0, active swap inode/mtime/size unchanged. Two stale failed service
flags reset after validation; alerts cleared. Historical cloud-init result retained,
no full provisioning replay/reboot, SSH/network/agent unchanged.

Prometheus chart/CR8Gi but stale admission imposed actual cgroup3Gi; anon~2.6Gi
left little file cache, causing direct reclaim/refaults despite host~7Gi available.
Scoped policy RAM correction + native existing-Pod resize to **request3Gi/limit8Gi**;
source catalog request4→3 because full4 would not fit node reservations. No restart,
same Pod/containers/start times/PID; actual cgroup8Gi. First admission apply rolled
back safely on stale-cache dry-run; reviewed guarded retry recorded2/3→3/8Gi.
No broad profile reconcile, cache drop, metrics deletion/retention/scrape changes
or alert weakening. Host5m majorfault~940→4.14/s; alert cleared, short sample only.
Existing preflight now checks admitted Pod and runtime status, not just CR intent.
82tests+12subtests passed,1skipped; independent HEAD reproduction of unrelated
old Grafana ownership fixture failure documented. Sources493de518/80ce10ab;
full receipts/boundaries: [dated acceptance](cloud-init-and-prometheus-memory-20261114.md).
Separate concurrent socrat5 migration8c919024 quiesces n8n/PR Agent; do not undo
its desired0 or cordon. Final remaining alerts: owner-acknowledged battery + n8n
unavailable during that separate source change. All6Ready,5SchedulingDisabled.
