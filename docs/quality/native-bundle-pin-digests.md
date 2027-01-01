# Native bundle pin digests

Per-pin render-digest history for the MULTI/PINS maps in
`services/public_entry/native_bundle.py`. Every entry below records the
measured delta its render digest moved on and the reviewed reason; no
image, port, probe, arg, env, mount, volume, selector, credential
reference or object set changed unless the text says otherwise.

## LiteLLM Muse profiles

In `9f67d2a41`, adding `muse-auto` and `muse-turbo` to the proxy model
list changes the LiteLLM render digest from `2d6cbb2f606c` to `d521badd17a5`.
Both profiles use the internal Muse gateway. Public routes and the
primary-only branding prefix are unchanged.

## LiteLLM bridge retirement and Muse input budget

In `d2c8bc251`, the eight-object LiteLLM render in `litellm_fixture.py`
moves from `fa5ffb79cb72` to `2d6cbb2f606c`. The `litellm-config` ConfigMap
removes `o-deepseek` and reduces `qwen3.8-27b` max input tokens from 114688
to 49152. The Deployment drops `DEEPSEEK_PROXY_API_KEY` (the
`deeperseeker-upstream` Secret reference) and updates `checksum/config`.
Restoring only those fields reproduces the previous digest exactly. The
other six objects, public routes and branding prefix are unchanged.

## Socrat bot image promotion 12d18200d

The bot owner digest moves from `90762f8309e8` to `9e0426ef8376`.
Replacing the single rendered `9ab36b302e73` image digest with its prior
`df6da29b4e21` value exactly reproduces the previous pin. The tag is not
rendered; routes, credentials and all other manifest fields are unchanged.

## spi-triage

The paused bot transport changes only the worker Deployment and its NetworkPolicy.
It removes internal bot HTTP egress, shadows the HTTP token and mounts the bot-spi
producer Secret for result intake. Selecting
`botTransport: http` instead would reproduce `61ac0cccaf36` from `b478f55c41d3`
across all 15 objects. Never resume HTTP with outstanding commands.

[Release 52957542020, attempt 2](https://github.com/alchemmist/homelab/actions/runs/52957542020/attempts/2)
built `c2b2e4a89`. The worker, both init containers, UI and broker use the
`7b71a6da179d` index. The worker selects `SPI_BOT_TRANSPORT=http` and checks
`import bot_transport` instead of patching `telegram_delivery.py` through an
emptyDir. Its scoped HTTPS token and Common dispatch lane are unchanged.
Restoring only the previous digest and `botTransport: legacy` reproduces
`b63ab73c50f2` from `61ac0cccaf36` across all 15 objects.

The broker CronJob now prefers `socrat-1` instead of `socrat-0`. Restoring
only the preferred hostname in the 15-object production render reproduces
`c8d2c457c60e` from `b63ab73c50f2`. Required hosts and routes are unchanged.

The Common dispatch promotion moves `27d1963b0d72` to `c8d2c457c60e`.
The worker, its two init containers, the queue UI and the GitHub broker
CronJob move to the shared `2930296b6058` image index. Only the worker gets
`SPI_RABBITMQ_DISPATCH=true`, a read-only projection of the SPI tenant CA,
username and password at `/rabbitmq`, and TCP 5671 egress to RabbitMQ Common.
The previous values reproduce the previous pin. The rendered HTTP entry,
selectors, ingress rules, ports and service identities are unchanged.

The worker NetworkPolicy adds `10.250.0.41/32` (socrat-5) to the existing
Kubernetes API egress rule on TCP 6443 for evidence reads. Removing just
that peer from the rendered manifests reproduces the previous digest
(`eb7212109eb7`), confirming that the HTTP routes and all other objects
are unchanged. The new digest starts with `27d1963b0d72`.

Both charts/spi-triage/templates/worker.yaml init containers ("patch-telegram"
and "require-existing-spi") ran without a resources block, so kube-linter read
their effective request as zero and reported unset-cpu-requirements /
unset-memory-requirements. Each is now bounded at 50m/96Mi requests and
200m/256Mi caps, matching what a one-shot sqlite/psycopg check needs. No image,
command, arg, securityContext, mount, env or selector changed; the resources map
is the only delta, so the render digest moves on nothing else.
See docs/quality/init-container-resource-bounds.md.

## syncthing

Both containers in syncthing-browser-oidc ran with no resources block, so
kube-linter read their effective request as zero and reported
unset-cpu-requirements / unset-memory-requirements. oauth2-proxy is now bounded
exactly as charts/openhands/templates/socrat-oidc.yaml bounds the byte-identical
image (v7.15.6@sha256:01da265f): 50m/64Mi/16Mi requests, 500m/256Mi/128Mi caps.
gui-bridge reuses the 10m/16Mi requests and 500m/64Mi caps that
public-entry-syncthing-policy.yaml already applies to this same stock nginx
image in this same release. No image, port, probe, arg, env, mount, selector,
replica, securityContext or object-set change: the resources map is the only
delta, so the render digest moves on nothing else.

Second delta, metadata.namespace only. Six of the fourteen rendered objects
carried no metadata.namespace while eight did, so kube-linter's resolver could
not always link them: it reported use-namespace x2 on the unpinned
syncthing-browser-oidc Deployment/Service, plus dangling-ingress for the Ingress
whose backend Service it could not resolve. Pinning only templates/oidc.yaml was
net zero - use-namespace closed and dangling-service appeared, the half-pinned
resolver breakage seen on wiki-runtime. Pinning all objects the chart renders
(oidc.yaml x3, the selector-less Endpoints in service.yaml, the basicAuth Secret)
closes use-namespace x2 and dangling-ingress with no new finding; the 2 residual
dangling-service findings predate this change and are the selector-less
syncthing-sync Services, which are correct by design (each Service is pinned to
one node-local instance via its matching Endpoints object) and unresolvable by a
single-release linter. Each of the six gains exactly one namespace line and
nothing else; the digested object set, names, and every spec field are unchanged.

## open-webui

Reverted the require-verified-migration root-filesystem seal (39c27ad35), so the
render loses exactly one field -- the init container's
securityContext.readOnlyRootFilesystem: true -- and nothing else. Measured: the
11-object render differs from the previous pin at that single path only; image,
replicas, ports, probes, resources, mounts, the main/nginx/prepare-tool-guard
containers and every selector are unchanged.
The seal was removed because docs/quality/open-webui-manifest-findings.md defers
read-only-root-fs until there is "writable-path evidence for the app, both
init-container roles, and nginx, plus disposable startup/restart/rollback tests
preserving the data volume". That gate covers this init container by name, and the
seal shipped on static analysis of its python -c alone, with no disposable test.
It is the same category as the three reverted unset-*-requirements fixes.
See docs/quality/open-webui-manifest-findings.md.
Both init containers ("require-migration-marker" and "prepare-tool-guard") ran
without a resources block, so kube-linter read their effective request as zero.
Each is now bounded at 25m/64Mi requests and 200m/256Mi caps -- a trivial
single-query or single-file-check workload. No image, command, arg,
securityContext, mount or volume changed; the resources map is the only delta,
so the render digest moves on nothing else. See
docs/quality/init-container-resource-bounds.md.

## schoolbot

Moved onto a dedicated zero-RBAC ServiceAccount: the render gains the bare
"schoolbot" ServiceAccount (automountServiceAccountToken: false), the Pod's
serviceAccountName/automount pair, and explicit metadata.namespace on the
Deployment, Service, Ingress and PVC. No image, replica, port, probe, resource,
credential reference, mount or selector changed. See
docs/quality/schoolbot-manifest-residuals.md.

The blog-apex rationale (www adapter validates both exact source Ingress
paths; only the combined private graph opts into apex, the standalone
adapter stays narrow) is part of the render() docstring in the module.


## service-vpn prepare.py re-pins

The three byte-identical charts/{socrat-bot,remark42,img-proxy}/service-vpn/prepare.py
copies gained typing/narrowing edits (bare asserts, `_g` casts, named constants,
`temporary.chmod`). The rendered service-vpn ConfigMap digests moved accordingly:

- img-proxy-service-vpn: c679e1c46e48fb0cd201e54e8f73ad46ebb1ca6c9fd5dfc9626d12d9e8877b33
  -> b8be043fe7fd946012b1b8c47b90e2c9b2adbb71aeb12e80bd8e316679f8cefa
- remark42-service-vpn: a0e3137c4dd6ce5da7941a42ae00f47450b7df3d824a2480905ce242472e6d48
  -> 4ef505913b63e6a163380bbb02a5ee5da6892d79acae78bdf45e63e6059fee49
- socrat-bot owner render (bot_routes gate):
  7a1007976d2708032d8cb0367180ae2b927538fa8c38adb5e1b6268c2235bf45 ->
  7219f6d95905ffdea7a207137576bf343429bc57311935232520be59775b5cb9

The Helm charts embed prepare.py into their service-vpn ConfigMaps verbatim, so
the pins are re-derived from the new render in the same pass; the JSON emitted
by prepare() and every PROFILE_*/REALITY_IDENTITY/TLS_POLICY refusal code is
byte-identical (fixture-diffed against the previous revision).

## open-webui tool_guard typing (quality pass)

charts/open-webui/files/tool_guard.py was restored to full lint/type policy
(docstrings, message folding, TRY300 else-block, typed jsonschema seam,
MAX_TRACKED_FAILURES constant). The ConfigMap content is the only chart delta
and moves the open-webui native HTTP owner render digest
abd5f657ff8f53c4350b609cc3ede70e8e807190b4bc75cc5226484950339fac ->
7f1d5730265f9edf353a7503d1f475d8fb6239709e61d38aed1ad8eb1fb4e95d in
services/public_entry/native_bundle.py PINS; no owner, alias, host, route or
service object changed. The sibling patch_tool_guard.py string folding in
the same ConfigMap moves the digest once more, to
222727d4d0fa051a19af81d6a1c416be3b44cfb2e0167939922e64c29c9993b1.

## openhands scoped-publisher typing (quality pass)

charts/openhands/files/steward/publisher.py was restored to full lint policy:
the duplicate-marker scan moved verbatim into an existing_issue() helper,
policy bounds became named constants, the payload bodies fold as adjacent
literals with byte-identical text, changes() takes its qa flag keyword-only,
and the prose anchors live in docstrings. The scoped-publisher ConfigMap
content is the only chart delta; the openhands native HTTP owner render
digest e23fc87599cfcddf6cf621dcb1209ce2ad0b028b4b44b07296e3d7feca317401 ->
807195fbb1456adb5bb2377da35a0f84071bbf3628a67a4e20857f4d9bebb56f in
services/public_entry/native_bundle.py PINS. Owners, aliases, hosts, routes
and services unchanged; test_publisher contracts pass byte-identically.

## openhands steward encoder typing (quality pass)

charts/openhands/files/steward/qa_video.py and install_ffmpeg.py were
restored to full lint policy: policy bounds became named constants
(MIN/MAX_FRAMES, MAX_FRAME_B64, viewport window, MIN/MAX_OUTPUT_BYTES),
encode() gained `frames: object`/`binary: str`/`-> bytes` types with a
docstring, the subprocess seams were narrowed with typing casts over the
single reviewed encode pipeline, and the install_ffmpeg docstring now
carries the restart-safe atomic-replacement note. The
monori-publisher-code ConfigMap content is the only chart delta; the
openhands native HTTP owner render digest
807195fbb1456adb5bb2377da35a0f84071bbf3628a67a4e20857f4d9bebb56f ->
c850787e45a0528cb95828399342a2149abd093227b078614aa2459697ec349a in
services/public_entry/native_bundle.py PINS. Owners, aliases, hosts,
routes and services unchanged; boundary/embedding contracts pass.

## observer access-controller typing pass

The Rancher public-entry observer scripts (observer_runner.py, fully
retyped to a Protocol-based controller surface, and observer_membership.py,
docstring/comment policy restored with the TRY004 keep-RuntimeError
contract kept) plus their wiki-runtime mirror, charts/n8n bridge and the
socrat-bot egress probe were restored to full lint/type policy. The
Pod/ConfigMap script bodies are the only chart deltas; every refusal
message, stage label, fail-closed boundary and rendered object set is
byte-identical outside those script bodies:

- rancher native HTTP owner render,
  3f6c1e85fba7a24dc7ec9918de85b23a353143263be306471e10d0e9316198bc ->
  4ff364e20d92e5ff237b144100eefb9da034349ed6fe90ead2d4a30f82837f31
  (native_bundle.py PINS, observer Membership scripts ConfigMap only)
- socrat-bot owner render (bot_routes gate),
  7219f6d95905ffdea7a207137576bf343429bc57311935232520be59775b5cb9 ->
  f13134a55602e42c9a1e2bcb513afc7233bc84fdfe50781c19cca07ff78554630
  (native_bundle.py bot_routes; telegram-egress-probe ConfigMap only)
- wiki-runtime owner render admission pin,
  20bb35f665d882e01bb67b75ac774f9c7e7e83a9f40c4bae9d6ae6529c15521b ->
  df3fb3c1b22b6545bf14497a4a1eedc79e3999f7b9da0c14e77605cc05b85bb5
  (routes/wiki.py; observer-membership ConfigMap only, vendors.json
  reviewed receipt updated in the same pass)
- n8n release render,
  5e1f726a4757ae3697d352f5543759aef6cea32d7f8ef2b23b73f30e767043c6 ->
  22150d817dab36ec38c2ee28d8c66607b6fc99fedfc3dd72a6591a6545fcc4d9
  (n8n_fixture.py; n8n-otel-log-bridge ConfigMap only,
  charts/n8n/scripts/n8n-otel-log-bridge.py is the sole source)

Owners, aliases, hosts, routes, services and refusal codes are unchanged;
membership/bridge/probe behavior tests pass byte-identically.

SPI release promotion and transport adapter: full render `86d0ec815aa0e9a11adcebeefecbd8fe9b35c4925e19900fd048abedb7a57c02` → `cafdce7613ed93972ca1de50723cd8065131a2c6bc38d3f0d29590d1767c2751`. Comparison against `a71586d40` changes five image references and only the retarget-bot init command argument; route, auth and Service objects are identical.

## Socrat bot Quality Graph upgrade

The image rollout in `e7c181394` follows the CI dependency update in
`socrat-bot@5db2360`. The complete render moves to `41059ebe85af`.
Substituting only the previous image tag and digest reproduces the exact
prior `9e0426ef8376` render. Routing, ports and workload placement are unchanged.

## Socrat bot Wishlist verifier

The complete render moves from `5b07132f8d45` to `aba9b7eb5afa`. Only the
bot Deployment gains the `wishlist-notifications` Secret volume and its
read-only `/run/notify` mount. Setting `wishlistNotifications=false`
reproduces the previous digest exactly. Public routes are unchanged.

## OpenHands mutation report delivery

The complete Helm render at `ebdfeb456` moves from `8181a0ba333a` to
`4dff5f118450`. Rendering `da281775e` with the same Helm binary and its
Git values reproduces the previous digest. The new objects are the spool
PV and claim, upload ConfigMap and Deployment, and two NetworkPolicies for
upload traffic to RustFS. The release bridge and publisher change their code
ConfigMaps and Deployment checksums. The pod quota rises from four to five;
CPU and memory limits stay fixed. No Service, Ingress or public route changes.

## OpenHands mutation bridge typing

The complete render moves from `4dff5f118450` to `ff15b7a64e88` after typing
the mutation bridge, socket handler and release dispatcher. The diff is
limited to the two code ConfigMaps and their Deployment checksum annotations.
Network policies, storage, quotas and public routing are unchanged.

## OpenHands session duration and Authentik startup probe

Comparing `e097d8b17` with `7486300bf`, the full OpenHands render moves from
`ff15b7a64e88` to `27728c7dbcf3`. The only changed field is the OIDC proxy
cookie lifetime, from 8 to 720 hours in `identity/openhands-oidc`. The refresh
period, session store, cookie security flags and public routes are unchanged.
The Authentik values digest moves from `e0142a4b032f` to `5f3edd49dc27`. The sole
change adds `server.startupProbe.timeoutSeconds: 8`. All other fixture files
match their previous pins. This review records existing settings only.

To verify the previous Authentik pin, remove both lines added by #1128 from
a temporary copy of `deploy/platform/authentik/values.yaml`: `startupProbe:`
under `server` and its child `timeoutSeconds: 8`. Compare the result byte for
byte with the file at `e097d8b17`. In the OpenHands render, replace the single
`--cookie-expire=720h` argument from `a37e3a577` with `--cookie-expire=8h`
before recomputing the full render digest.

## OpenHands release diagnostics cleanup

Independent Helm renders of `207093a9f` and `b1762caf9` contain the same 38
objects. The digest moves from `ada30712ef1f` to `2f5aaf5014ab`. Only the
`release-bridge` ConfigMap's `release_bridge.py` (typing, formatting and list
construction) and the Deployment's `code-sha` changed. The new annotation
matches the independently hashed bridge and publisher sources. Routes, TLS,
OIDC, RBAC and network policies are unchanged.

## OpenHands Canvas outage handling

Independent Helm renders of `5c883ddf4` and `3c9e0c39f` contain 38 objects each.
The digest moves from `f86a095cbf83` to `6afcc42d8d8c`. Only `release_bridge.py`
in the `release-bridge` ConfigMap and the Deployment's `code-sha` changed.
The bridge now counts transient Canvas failures separately from repair attempts.
Both annotations match independently hashed sources. All other fields, including
routes, TLS, OIDC, RBAC and network policies, are identical.

## OpenHands retry helper

Extracting the retry loop and formatting the bridge changes the OpenHands digest
from `6afcc42d8d8c` to `08f253697f13`. Independent Helm renders against `7e8d1905b`
and the updated chart contain 38 objects each. Only the `release-bridge` ConfigMap's
`release_bridge.py` and the Deployment's `code-sha` differ. Both annotations match
independently hashed sources. All other fields are identical.

## OpenHands Canvas fallback

Independent Helm renders of `e12730a97` and `925d1c8b5` contain 38 objects each.
The digest moves from `08f253697f13` to `5cc651cd34f7` because the release bridge
now validates and selects a fallback profile after transient provider failures.
Only `release_bridge.py` in the `release-bridge` ConfigMap and the Deployment's
`code-sha` differ. Both annotations match independently hashed sources. Routes,
TLS, OIDC, RBAC, network policies and all other fields are unchanged.

## Release bridge lint corrections and Socrat Bot promotion

The OpenHands render moves from `2da35f4f43b4` to `36575b13b955`. Restoring
only `release_bridge.py` in the release-bridge ConfigMap and the matching
Deployment pod-template `code-sha` annotation reproduces the previous render.
The clock still checks outstanding releases before reading main, and voice
announcement remains conditional on the journal flag.

The Socrat Bot render moves from `aba9b7eb5afa` to `2b2a4e6ec0ce` after
`10b66a534`. Reversing the promoted image digest and source tag in the
render reproduces the previous digest. Neither change alters the routes.

## OpenHands release dispatch and bounded publish retries

Comparing `d0dd7e56c` with `0de157756` moves the OpenHands digest from
`36575b13b955` to `3646dadbd12c`. Both renders contain 38 objects. The bridge
now dispatches Monori releases directly, records a receipt after dispatch and
requests cancellation or a bounded publish retry for eligible runs. Only the
`release-bridge` ConfigMap's `release_bridge.py` and the Deployment pod template's
`code-sha` changed. Each annotation matches the concatenated mutation bridge,
release bridge and publisher sources. Reverting those two fields restores the
previous render exactly, including all public routes, TLS, OIDC settings,
network policies and RBAC.

### Wishlist-only bot responder and paused alert intake

The bot render changed from `b09b479e` to `2857e923` only in the bot Deployment and its AMQP PrometheusRule. The only projected channel is `bot-wishlist`; alert responder mounts and enabled-channel checks were removed. All Services, selectors and ingress paths are unchanged. The n8n extension is loaded with both AMQP publisher replica counts and admission settings off.

### Staged SPI responder

Stage the SPI responder independently alongside Wishlist on the verified empty lane with an expiring read/link grant. The existing HTTP worker cannot publish AMQP. Verify receipt intake in paused mode before the first publication. Neither alert lane is enabled. No changes to routes or Services.

### Staged SPI command publication

`b478f55c` to `dabccb37`: the only rendered delta is `SPI_BOT_TRANSPORT` from `paused` to `amqp`. Apply this stage separately after the paused rollout, receipt review, confirmed responder availability and a fresh idle check. Do not merge the stages together.

## Retire the Monori release repair path

The OpenHands render moves from `98be30206797` to `101d77f99065`. The
bridge no longer mounts the Canvas key or PVC, serves the agent publisher
on 8092, or permits bridge-to-Canvas traffic. Its ConfigMap and pod checksum
change together. The authenticated n8n port on 8091 still handles the
mutation sweep and the legacy release clock during cutover. No public
entry, SSO, application storage or production rollout resource changes.
