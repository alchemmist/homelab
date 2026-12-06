# Tavrik corporate VPN pilot

## What was verified on Socrat

On 2026-12-03, after `4a02cc7bb`, the running **backend container** read one
anonymous LDAP RootDSE entry and received `1` from BI `SELECT 1`. Public HTTPS
returned 200. This verifies both forwards at that time, not user authentication,
BI business permissions, reconnect behavior or backup/restore. The application
owner separately checks a normal login and a read-only order lookup.

This is not the cluster's [3x-ui application egress](../../network/vpn-egress/service-vpn-egress.md).
PHP connects to `127.0.0.1:1389` and `127.0.0.1:11433` in the **web Pod's**
shared network namespace. The sidecar forwards those TCP connections through
Fortinet. It does not send arbitrary web, MariaDB or node traffic through VPN.
Loopback is private to the Pod, not to the individual container.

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
   fsGroup 10001), copies the six expected files into its own 0700 subdirectories
   in a bounded memory emptyDir, sets files mode 0600 and runs the offline identity
   check. Copying is idempotent for init retries. Only the init sees the source
   Secret; only init and VPN sidecar see the private runtime volume.
3. The VPN sidecar runs the reviewed `serve` CLI as UID/GID10001, read-only rootfs,
   RuntimeDefault, drop ALL, no privilege escalation or service-account token.
   One authentication attempt per Pod: OpenConnect may reconnect its existing
   session for 30 seconds. When it ends, the client cleans up and parks with
   VPN_RESTART_REQUIRED until termination; no repeated password login loop.
4. A separate `tavrik-app-vpn` Secret preserves the current APP_SECRET, BI identity
   and remaining app values, changing only LDAP_URL and BI_DSN to the fixed
   loopback entrances. The original `tavrik-app` is retained for Git rollback.
   The approved plain-LDAP-over-VPN flag becomes true only with VPN enabled.
5. The migration Job has no VPN configuration, app credentials or personal VPN
   identity. PHP/nginx do not mount VPN identity or runtime files. The Service and
   ingress NetworkPolicy still expose only HTTP, with no VPN entrance published.
6. Existing readiness remains DB/schema/photo based; external LDAP/BI failure
   returns the application's 503/retry state and does not remove the whole UI from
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
actual init copy twice with disposable fixture files and validate 0600/0700.
The client has separate CLI/synthetic tests and independent reviews. Live local
acceptance proved Fortinet authentication, VPN DNS, anonymous LDAP RootDSE and
BI SELECT 1 after normalizing server MTU 65468 to userspace MTU 1280. Repeat network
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

## Release and incident checklist

Before merging into auto-sync, confirm the image digest exists for the node
architecture. In namespace `tavrik`, prepare `tavrik-vpn` with `config.json`,
`username`, `password`, `client-cert.pem`, `client-key.pem`, `verified-server.pem`;
prepare `tavrik-app-vpn` with the original application keys and **only** the two
endpoint changes. Verify loopback host and port privately; do not dump the DSN,
Secret YAML, environment or client config to tickets. Plain LDAP is permitted
only for the approved local forward, not an arbitrary remote `ldap://` URL.
Run `uv run pytest -q tests/medium/test_tavrik_chart.py`. Schedule the first rollout
with the owner: `Recreate` stops the previous web Pod before starting the new one.

| Symptom | First check and action |
| --- | --- |
| Pod stuck before web starts | Inspect Pod events for missing Secret/key or pull errors. Check init termination status. The init validation is offline; passing it does not authenticate to Fortinet. |
| `3/3 Running`, both ports refuse connections | Check sidecar status markers and directory modes below. A parked client is alive but not forwarding. Do not restart repeatedly or reset the password on this evidence. |
| `VPN_RUNTIME_INVALID`, directory mode `2700` | Known incident: `fsGroup` on the memory volume caused new directories to inherit setgid. GNU `chmod 0700` preserved it. The client required exactly `0700` and refused **before** its authentication attempt. Keep the Git init fix: `chmod g-s` on both directories, then `chmod 0700`; do not relax the validator or grant privileges. |
| `VPN_RESTART_REQUIRED` with correct modes | This is an end state, not the cause. Check the preceding sanitized reason, certificate validity, gateway reachability and corporate session policy with the owner. After correcting the cause, do one controlled Pod replacement. Rotated source Secrets are not automatically recopied into an existing Pod. |
| LDAP works but BI fails (or vice versa) | Test each forward from `backend`, not from a separate debug Pod. Check the failing target/port and its application credentials with the owner. Successful anonymous LDAP discovery does not validate user login. |

Read-only checks on the Socrat context; no certificate, password or business
row should appear in the output:

```sh
kubectl -n tavrik get pods
kubectl -n tavrik logs deploy/tavrik -c corporate-vpn --tail=80 | grep -oE 'VPN_[A-Z_]+'
kubectl -n tavrik exec deploy/tavrik -c corporate-vpn -- stat -c '%a %u %n' \
  /vpn-runtime/session-root /vpn-runtime/session-root/identity
# Both: 700, UID 10001.
kubectl -n tavrik exec deploy/tavrik -c backend -- php -r '
$l=ldap_connect(getenv("LDAP_URL")); ldap_set_option($l,LDAP_OPT_PROTOCOL_VERSION,3);
ldap_set_option($l,LDAP_OPT_NETWORK_TIMEOUT,5);
$r=@ldap_read($l,"","(objectClass=*)",["supportedLDAPVersion"],0,1,6);
$ok=$r && ldap_count_entries($l,$r)===1; echo $ok?"LDAP OK\n":"LDAP failed\n"; exit($ok?0:1);'
kubectl -n tavrik exec deploy/tavrik -c backend -- php -r '
try {$p=new PDO(getenv("BI_DSN"),getenv("BI_USER"),getenv("BI_PASSWORD"));
$ok=(string)$p->query("SELECT 1")->fetchColumn()==="1";} catch(Throwable $e){$ok=false;}
echo $ok?"BI OK\n":"BI failed\n"; exit($ok?0:1);'
```

If rollback is needed, revert **only the VPN activation settings** in Git,
including the plain LDAP flag and application Secret reference. Preserve newer
image pins, migration history, PVCs and Secrets. Rollback restores the prior web
configuration; it does not provide an alternative path to corporate services.
