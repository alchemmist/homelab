# Tavrik corporate VPN pilot

## Scope and acceptance

The working Fortinet client is OpenConnect plus ocproxy in the web Pod's network
namespace. It forwards only loopback TCP 1389 to corporate LDAP and 11433 to BI.
No TUN, NET_ADMIN, host networking, node route/DNS changes, proxy Service or direct
fallback is introduced. MariaDB, photos, Ingress and cluster DNS retain their
existing paths. The user's personal VPN identity and existing K2 BI identity are
explicitly authorized for this pilot. This is not a dedicated service identity.

1. A separate pinned VPN image is published before this change is merged; both
   paired values identify the same existing digest. No placeholder image may be
   merged into the auto-syncing application.
2. An unprivileged init container reads only `tavrik-vpn` (projected mode 0440,
   fsGroup10001), copies the six expected files into its own 0700 subdirectories
   in a bounded memory emptyDir, sets files0600 and runs the offline identity
   check. Copying is idempotent for init retries. Only the init sees the source
   Secret; only init and VPN sidecar see the private runtime volume.
3. The VPN sidecar runs the reviewed `serve` CLI as UID/GID10001, read-only rootfs,
   RuntimeDefault, drop ALL, no privilege escalation or service-account token.
   One authentication attempt per Pod: OpenConnect may reconnect its existing
   session for30seconds. When it ends, the client cleans up and parks with
   VPN_RESTART_REQUIRED until termination; no repeated password login loop.
4. A separate `tavrik-app-vpn` Secret preserves the current APP_SECRET, BI identity
   and remaining app values, changing only LDAP_URL and BI_DSN to the fixed
   loopback entrances. The original `tavrik-app` is retained for Git rollback.
   The approved plain-LDAP-over-VPN flag becomes true only with VPN enabled.
5. The migration Job has no VPN configuration, app credentials or personal VPN
   identity. PHP/nginx do not mount VPN identity or runtime files. The Service and
   ingress NetworkPolicy still expose only HTTP, with no VPN entrance published.
6. Existing readiness remains DB/schema/photo based; external LDAP/BI failure
   returns the application's503/retry state and does not remove the whole UI from
   service. VPN end-to-end health is verified separately; Pod Ready alone is not
   VPN acceptance. No dependency probe forces repeated authentication.
7. Disabled VPN renders no VPN init/sidecar/volumes. Disabling it alone does not
   rewrite Secrets or silently restore a direct route. Rollback restores the
   preceding values/image set and original appSecretName; do not delete PVCs or
   reset APP_SECRET. A parked client is retried by a reviewed new Pod rollout
   after correcting its cause; secret rotation needs the same controlled rollout.

## Verification

Offline: render enabled/disabled cases, validate restricted security and exact
Secret mount boundaries, reject incomplete VPN image/configuration, exercise
actual init copy twice with disposable fixture files and validate0600/0700.
The client has separate CLI/synthetic tests and independent reviews. Live local
acceptance proved Fortinet authentication, VPN DNS, anonymous LDAP RootDSE and
BI SELECT1 after normalizing server MTU65468 to userspace MTU1280. Repeat network
acceptance from the actual Pod after the approved rollout, then user LDAP login
and a read-only order query. No business mutations are part of the network smoke.

The documented local Docker runtime smoke remains a DB/web baseline: it explicitly
renders VPN disabled, plain LDAP disabled and the synthetic `tavrik-app` fixture,
even when release values enable the VPN. Its rendered clients must resolve every
Secret reference from local synthetic fixtures and retain their liveness checks.
It neither mounts VPN identity nor starts a corporate connection; actual-Pod VPN
acceptance is a separate operator-controlled check.

The VPN Secret name must be 1–253 characters and satisfy the chart DNS name
pattern. Schema validation rejects longer names before rendering workloads.
