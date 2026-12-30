# Private fixture file runtime

Disabled by default; no Application installs this chart. Enable only in a dedicated
trusted staging namespace named `public-file-fixture-*`, with `disposableFixture=true`, `fixtureSecretName`
and a reviewed entrance `nodeName` and `routeConfigMapName` explicitly supplied. No credentials are created, fetched
through the API, or authorized by RBAC. Missing Secret/key projections prevent
startup. The supplied Secret must contain only disposable `tls.crt` and `tls.key`.
Never point this chart at production keys.

The separately owned ConfigMap's `routes.yaml` must be a reviewed Traefik **HTTP**
dynamic configuration. Keep TLS options/certificates, TCP/UDP routers and secrets
out of it: namespace ConfigMap writers are trusted configuration administrators.
This chart does not compile or approve routes. Preserve explicit priorities,
matching scope and verified backend TLS/SNI. The four-owner compiler admits native
backend authentication only; it rejects any router middleware field. Owners requiring
ordered middleware must remain unpublished until their complete chain is supported;
missing dependencies must block publication, never strip authentication. Do not
supply arbitrary unreviewed configuration or use this as a production gateway.

Only websecure TCP/8443 is bound, behind a ClusterIP. Strict default SNI and
entrypoint TLS are configured independently of public routes. No dashboard,
Kubernetes discovery, host sockets, API token, Secret objects or RBAC grants.
Ingress is limited to labeled probes in the same dedicated fixture namespace; namespace and
label write/exec privileges must be reviewed. NetworkPolicy enforcement is a
prerequisite, not proven by rendering.

Egress is denied by default, including DNS. For a Monori-only rehearsal,
`monoriFixtureEgress=true` opens the dedicated policy for this release's runtime Pods:
`monori/app=monori` TCP/8000 and `kube-system/k8s-app=kube-dns` UDP/TCP 53.
Both namespace and Pod labels are required in each peer. The policy does not
admit other owners, Monori backend ports, arbitrary selectors or IP ranges.
It is separate from the ingress/default-deny policy. To withdraw this grant,
keep the release enabled and set `monoriFixtureEgress=false`: the same policy
now renders `egress: []`. Verify the live policy and a fresh upstream connection.
Disabling the entire chart first under `prune: false` does not revoke existing grants. This chart has no Argo Application.

[Private traffic rehearsal](https://github.com/alchemmist/homelab/pull/800#issuecomment-7256710687):
four native routes were exercised with disposable certificates and explicitly
scoped temporary egress on each entrance node. Only Monori egress is packaged
here. No public port, production TLS key, user login or site outage was tested.

### Render the complete Monori fixture offline

`python -m services.public_entry.monori_fixture --site moscow` emits both the
owner-compiled routes ConfigMap and the chart resources. Choose `home`, `nl` or
`moscow`. Every document explicitly targets `public-file-fixture-monori-<site>`;
there is no Namespace, Secret, RBAC, public listener or apply/sync step. An
operator must separately verify ownership of the dedicated namespace and provide
only a disposable TLS Secret named `monori-disposable-tls` there. The default
render is closed; `--allow-frontend` opens the exact rehearsal policy. Rendering
again without the flag produces an in-place withdrawal, not a deletion. Do not
redirect a failed command over a known-good manifest; stage and verify first.

### Combined native owner rehearsal on Moscow (3 December 2026)

`uv run python -m services.public_entry.native_bundle` emits only the supported
private HTTP graph, not a certificate, policy, listener or Kubernetes manifest.
It checks the Git/Helm inputs before emitting any router. Do not pipe this into
a production listener. Includes the native Venice HTTP bridge, both Open WebUI
names, Cats, Schoolbot, Search, the Grafana/Rancher **policy proxies**, the two
separate Syncthing proxy ports, and the bearer-gated MCP path. Not the browser
debug port, Grafana/Rancher upstreams, Syncthing GUIs, private WebUI cert or an
MCP invocation. Preserve upstream authorization; a change to the pinned source
or complete owner render requires review rather than automatic repinning.

On socrat-4 we installed the file-runtime chart in disposable dedicated
namespaces with a freshly generated one-day test leaf, no API credentials,
ClusterIP only, ingress isolation and egress restricted to DNS and the exact
Service target selectors/ports. Used a loopback port-forward with canonical
SNI, trusting only that test certificate. Successive graphs for 13, 18 and 23
names passed. On the final graph all 22 managed names matched their bounded
anonymous native HTTP contracts (including Monori, OIDC/unauthorized responses
and both Syncthing roles). External-DNS Schoolbot separately passed `/api/health`
with its expected JSON contract. No callbacks, webhook posts, external actions,
provider-wide discovery or public sockets. Deleted fixture namespaces,
port-forwards, test keys and policy grants. No source owner was synced.

Separate live, namespace-scoped Certificate/CertificateRequest observation:
22/23 sources for the final graph had a current strict issuance anchor; the
blog source (www plus apex SANs) lacked a current revision. No Secret GET or
issuer change. An issuance anchor is not approval of namespace writers, local
key delivery or proof of a publicly trusted endpoint. Do not move production
keys into this fixture. The running Moscow controller is still the blog-only
private rehearsal: the test certificate and these staged routes are **not**
an upgrade of that controller. Remaining multi-owner/middleware paths and the
issuance-bound private runtime require separate implementation and wire tests.

Follow-up: `--argo-archive /path/to/argo-cd-10.20.14.tgz --harbor-prefix-mode
literal` adds the pinned archive-checked Argo HTTPS backend (verified upstream
SNI) and Harbor's five reviewed file routes. The flags belong to
`python -m services.public_entry.native_bundle`; no chart downloads or live
changes are made by that command. One combined graph on socrat-4 served all
25 tested names (24 managed plus Schoolbot) with the disposable frontend leaf.
Argo anonymous applications denial and version, and Harbor `/v2/` challenge,
`/v2` and API ping matched without a token request. The first client setup
rejected a typo in the expected Harbor selector before namespace creation;
not counted. The corrected run verified the exact selectors, and the explicit
CLI render matched the exercised graph byte-for-byte. Removed the namespace,
local temporary certificate/key and port-forward. This isolated file-only
listener does not establish route priority against other providers or install
publicly trusted certificates on the permanent controller.

The SPI UI and OpenHands additions preserve the native OIDC-facing Services
(not the worker or backend), SPI priority 160, and access-log/tracing opt-outs.
`--bot-prefix-mode literal` adds the pinned Socrat Bot graph: exact root and
callback, three prefix routes; never a root catch-all. On socrat-4 the combined
graph passed all 27 managed host contracts plus external Schoolbot using a
fresh disposable frontend certificate. Only anonymous requests: OpenHands
fresh login challenges and unauthenticated auth check, SPI login challenge,
Bot anonymous root; no callback, webhook, token request or real login. Two
temporary ingress policies admitted only the dedicated fixture namespace and
runtime Pod label to `identity/openhands-oidc:4180` and
`automation/spi-queue-ui:8080`. Removed both policies, the namespace, local
key and port-forward. This does not grant the permanent controller those paths
or install trusted public keys. Nine managed names are still outside this graph.

`--litellm-prefix-mode literal` composes both native LiteLLM roots and the
higher-priority `/branding/` prefix on the primary name only. The compiler
pins both Argo source selections and all three offline renders; neither app
is synced and no Job is run. The same isolated Moscow listener matched the
anonymous API-key denial on both `/v1/models` endpoints. The first branding
GET exceeded the witness size limit and was not counted. A bounded range
GET on `/branding/socrat-icon-v1.png` then returned 206, image/png and 32
bytes starting with the PNG signature. No inference, token or model list.
Combined fixture coverage: 29/36 managed hosts plus external Schoolbot;
not permanent listener or public CA acceptance. Removed the disposable grants,
namespace and port-forward after both runs.

`--n8n-prefix-mode literal` adds all the owner's n8n routes together: root,
nine machine paths (including original equal-priority literal prefix overlaps
with the same backend), and the priority-300 password POST deny. Only that
exact router may reference `noop@internal`; no general internal providers are
admitted. In a combined socrat-4 rehearsal GET `/rest/login` returned 401;
empty POSTs to `/rest/login` and `/ReSt/LoGiN/` both returned the internal 418.
Native health and workflow denial matched. No credentials, workflow execution,
webhook, OAuth callback or MCP request. All 30 managed names plus Schoolbot
passed their anonymous contracts with a disposable leaf. Removed the fixture
and temporary backend grants. No public controller, key or listener was changed.

The combined graph also opts into the exact blog apex after checking its
separate catalog entry and both source Ingress paths. The standalone www-only
adapter is unchanged. For `spi-evidence.socrat.alchemmist.xyz` the pinned
RustFS owner render supplies the identity-namespace gateway (priority 150),
not direct console or storage access. The canonical RustFS host and alias
still share their pinned TLS source; the alias does not implement the canonical
host. On socrat-4 the apex returned the expected blog title, and the synthetic
nonexistent evidence path gave the exact 308 to its canonical HTTPS path (not
followed). All 32 managed host checks plus Schoolbot passed in the same private
run with disposable frontend trust. Removed the isolated namespace, TLS files
and exact temporary grants including the gateway's TCP/8080 grant. No actual
evidence was retrieved, no public keys deployed and no public cutover.

`--portal-prefix-mode literal` combines the socrat-home root with only the
tracked `/public/` reader on `socrat.alchemmist.xyz` (priority 155). Both owner
renders and the split catalog ownership must match. This does not import the
unmanaged priority-160 HOME route to RustFS port 9000. In the Moscow fixture
`GET /` returned 200 and the portal title, and the known public PNG returned
the expected 206 range, Content-Range and prefix bytes. The entire graph passed
33 managed host contracts plus Schoolbot with disposable trust. Removed the
isolated namespace, local key, port-forward and temporary backend ingress grants.
No change to the actual portal, bucket policy, public TLS key or relay.

`--netbird-prefix-mode literal` includes the managed NetBird host only. The
private graph sends Management and Signal over h2c to the dedicated gRPC
forwarder, leaves ordinary HTTP on its own Service, and keeps exact `/relay`
ahead of its lower-priority prefix. No route for the fixed VPS relay. On
socrat-4 both fixture runs returned the expected anonymous REST denial,
nonempty native GetServerKey response, and registration header from Signal
ConnectStream while the request side remained open with no DATA. Canceled
the ephemeral streams; no credentials, enrolled peer, real relay session or
VPN traffic. First run: unrelated Socrat Bot root returned HTTP 503 rather
than its login response. Bot Deployment subsequently 1/1; a separate full
run matched all 34 managed hosts plus Schoolbot. Cause not established; not
continuous availability evidence. Both namespaces and scoped grants removed.
No change to the permanent listener or public key distribution.

`--fixture-local-rustfs` is an explicit **disposable-only** final extension,
not general middleware support. It pins the whole RustFS owner and emits four
canonical routes together: outpost 200, public reader 155, evidence gateway
150 and console 100. Only the console uses the exact forward-auth self-call,
without trusting the forwarded identity header and with `/fixture/tls.crt` as
the test trust anchor. The generic bundle composer still rejects arbitrary
middleware. Do not mount production keys or enable this on a public listener.

For this rehearsal the disposable Pod mapped just the canonical RustFS name
to 127.0.0.1 and bound HTTPS on **Pod** port 443 (no host socket, no public IP,
no added capability; Pod-local unprivileged port threshold 0). The fixture
Service targeted the named listener; client probes used loopback port-forward.
An anonymous root GET redirected to the expected Authentik authorization URL;
outpost ping returned 204 and the known public PNG matched its range contract.
All 35 managed names plus Schoolbot passed in the same graph. In a separate
fresh fixture, removing only the forward-auth test CA made the protected root
return 500 while ping and the public PNG still passed. No redirect followed,
user login, evidence object, console session or production ACL test. Removed
both namespaces, grants, private material and port-forwards. This does not
establish a public TLS source for the permanent controller.

`--fixture-observed-authentik` adds the **observed** Authentik surface: server
root, quiet-mono prefix (120), Authwall prefix (160), and the two exact password
paths (160). The updated fixture also keeps the four exact signup paths at
priority 160 on `password-self-service`, including its validation script and
flow path. Their presence and backend were checked on the live identity Ingress;
no signup, flow submission, account creation or user login was attempted.
Live password routes also include a shadowed priority-150 redirect;
never install it as a fallback if the winning password Service is unavailable.
The Git Authwall chart currently says `/wallpapers` while the serving Ingress
uses `/authwall`. Do not migrate either the path or its application in this
fixture. Review that drift before permanent deployment; source fingerprints
alone do not detect a change to the live owner.

One disposable Moscow run passed all 36 managed names plus external Schoolbot.
On the IdP, Monori discovery matched; both exact password GETs returned 302
with the expected distinct destinations, not followed. Both `/authwall/scene.css`
and `/-/quiet-mono/v1/nature/scene.css` returned nonempty CSS with status 200.
No sign-in, password change, authorization code, callback, or user session.
Removed private resources and backend grants. No new permanent certificate,
public site isolation or public ingress handoff is implied.

Post-rebase repeat on published `4e5e2841b9e871a48df7bed4f93ce3920defaa8d`:
all 36 managed names matched their bounded anonymous HTTPS contracts on one
disposable Moscow listener, plus the separate external Schoolbot health check.
Preceding run on `436f16622` matched 35/36: the Wishlist stylesheet had changed.
The 21800-byte served CSS matched blob `a6d89c7884d57cdd29e228c0c35e34e23da9eab7`
from the deployed Wishlist source `410fd598`; retained exact size, digest and
negative path checks. No registration or production key access. Removed the
fixture, scoped grants, port-forward, temporary kubeconfig and SSH tunnel.
Disposable CA only; not permanent TLS, public local termination or site survival.

### Private TLS generation selection and withdrawal

Disposable socrat-4 run, chart baseline `3d573ed6f`, no production key reads.
Mounted three separately named synthetic TLS Secrets: two generations for the
same test SAN and a neighbor for a different SAN. Test-only rendered overlay;
no API token, external upstream, public binding or permanent controller change.
Two exact SNI routers, strict SNI and a projected file-provider ConfigMap selected
the cert/key paths. An independent client used fresh TLS connections, explicit
test trust, hostname verification and leaf fingerprints. With the Pod left in
place, switching from generation A to B was seen after 80.5 s, removal from the
served set produced a TLS unrecognized-name alert after 89.1 s, and restoring
B took 60.7 s. Neighbor fingerprint stayed correct at sampled transitions.
Times include projection, reload and polling, not a revocation deadline. This
withdraws a served identity; it does not erase the still-mounted files or end
existing sessions. Initial startup/empty-router trials did not establish the
trusted baseline and were excluded. Deleted the namespace, port-forward, test
keys, kubeconfig and SSH tunnel. This experiment neither approves a writer nor
establishes production certificate provenance, delivery or renewal.
