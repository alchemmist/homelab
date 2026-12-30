# Offline cross-render correctness sweep

> Historical record: the `make manifests` gate was removed in 51a1fb2. Counts, findings and commands below predate that removal and are not runnable today; the remaining offline checks are `python -m ci.quality.charts --schema-inventory` and the focused tests named in each note.


Second pass over the open manifests lane after the defaults-target namespace
change in `use-namespace-residuals.md` (777 → 762 at `11974025c`). The lane is
still open debt, so `make manifests` exits non-zero both before and after; this
note records what a whole-inventory sweep found and, more usefully, what it
ruled out, so the next pass does not re-derive it.

Method: every target in `ci.quality.charts.targets()` is rendered offline
through the checked harness and inspected as parsed objects. No cluster, no
registry, no secret, no live read. Pinned kube-linter 0.8.3 with
`ci/quality/kube-linter.yaml`, Helm 3.19.0. Nothing here suppresses, waives or
claims green; no rule was disabled and no baseline was edited.

## Ruled out with measurement

Each row is a defect class a reasonable reader would expect to be real. None is.

| check | result | why |
| --- | --- | --- |
| probe `port` names not declared by the container | **0** | every named probe port resolves to a declared port |
| numeric probe port outside `containerPort` | **0** | same, first-party charts only |
| exec probe on a container that declares no port | 3, valid | `closed-health` uses `exec` + `wget` against localhost, which needs no declared port |
| `readinessProbe` without `livenessProbe` on a ported container | 0 | remaining `no-liveness-probe` are Jobs, CronJobs and portless sidecars |
| `secretKeyRef` key absent from a Secret the **same chart** creates | **0** | re-derived over all 66 own-chart targets |
| pod naming a ServiceAccount absent from its own render | 2 | both `identity-runtime` in `authentik-0`; supplied by `authentik_accounts()` peers, not a defect |
| Service `targetPort` that no matching workload exposes | 152 flagged, **all false** | matching by `spec.selector` alone crosses releases and sidecars in shared namespaces (`llm`, `cattle-monitoring-system`); numeric `targetPort` is legal without a matching `containerPort` |
| `resources.requests` above `limits` | **0** | — |
| Egress-denying NetworkPolicy while the spec uses `.svc.cluster.local` | 1 | vendored `charts/litellm/charts/redis` |
| cross-chart `X.svc` reference to a Service no render creates | 5 | 3 are `closed-health` probing external hosts, 2 match a `<ns>.svc` form, not a Service name |
| probe timeout/failureThreshold arithmetic contradictions | 0 | first-party charts |
| NodePort collisions in the kube-linter-checked set | 0 | no first-party Service uses `type: NodePort` |
| hard-coded nodePort in the `30000-32767` range | 1 | `wiki-runtime` static ConfigMap, offline data, not a Service |
| pod missing `automountServiceAccountToken` | 1, **must stay** | see below |
| `default-service-account` | 0 | no pod runs on the namespace default account |

### The one pod without automount disabled is correct

`observer-membership` (`rancher-2`) is the only first-party pod that omits
`automountServiceAccountToken: false`. It is not an oversight and must not be
"hardened". `deploy/platform/rancher/public-entry/files/observer_membership.py`
reads `/var/run/secrets/kubernetes.io/serviceaccount/token` and uses it as a
Bearer token to `get`/`patch` `management.cattle.io` UserAttributes; the
projected token **is** the workload's credential, and the ClusterRole it binds
grants exactly those verbs. Setting the flag `false` would silently stop
observer revocation, the same failure `docs/records/handoffs/storage-followup-20261120.md`
had to diagnose once already (`Existing scheduled Jobs succeeded after the fix`).
The cluster-wide baseline lives in `deploy/kubernetes/bundle.d/`, which this
harness does not render, so 225 in-chart automount settings are the norm and this
pod is the deliberate exception, not the other way round.

## Corrections

Two claims in the first draft of this note were wrong, and one whole method was
broken. Recorded here rather than quietly rewritten, because the same traps will
be reachable again.

1. **`OBSERVER_IDP_READ_TOKEN_FILE` and `WIKI_BOOTSTRAP_SECRET_FILE` are not
   `read-secret-from-env-var` findings.** Both are plain `value:` strings holding a
   mount path (`deploy/wiki-runtime/chart/templates/deployment.yaml:107,118`), and the
   rule only fires on `valueFrom.secretKeyRef` / `envFrom.secretRef`. The rule never
   touches path-valued variables. Any argument that this rule is inflated by
   path variables is false.
2. **There is no ExternalSecret, SOPS, SealedSecret or SecretProviderClass layer in
   this repository.** `grep -rln 'ExternalSecret|SecretStore|SealedSecret|sops'
   --include='*.yaml' deploy/` returns nothing. Secret objects are created out of band;
   the vendored `charts/litellm/README.md` states the contract plainly: "Create the
   Secret under the name the chart expects". So the value shape of these Secret
   **keys** is not knowable from the repository at all — not "not rendered here".
3. **A target filter of `"/charts/" in str(target["chart"])` matches nothing useful
   and discards almost everything.** `target["chart"]` is an absolute path
   (`/private/tmp/mz/morning/charts/authentik`), so the substring `/charts/` is present
   in every first-party chart too. That filter reduced 66 auditable targets to 8 and
   silently produced two rows of this note. Compare with `os.path.relpath(chart, ROOT)`;
   that excludes exactly 5 targets, all genuinely vendored subcharts:
   `charts/litellm/charts/{postgresql,redis}` plus their `charts/common` and
   `charts/uptime-kuma/charts/gatus`.
   Both rows are now **re-derived, not re-confirmed**, and one original claim was wrong
   even where its number was right: the two dangling `serviceAccountName` values are
   `identity-runtime`, not `authentik-0`, and they are resolved not by the render but by
   `authentik_accounts()`, which injects the ServiceAccounts from
   `deploy/authentik/foundation.yaml` as lint peers for `authentik-0`
   (`ci/quality/charts.py:328,625`). `identity-runtime` also sets
   `automountServiceAccountToken: false`, so it is the hardened account. Cross-release
   `dangling-*` findings resolve the same way through `RELEASE_PEERS`
   (`ci/quality/charts.py:325`), so a "missing peer" finding in this harness is evidence
   about the harness's peer list before it is evidence about a chart.
   The `92 / 7` non-isolated split was also from that pass; see the corrected `90 / 7`.

## Method that produced the trustworthy numbers

`sys.path.insert(0, ROOT)`, iterate `ci.quality.charts.targets()`, skip vendored
subtrees by **relative** path, and treat `render()` returning `None` as "render
failed" (5 targets do fail, all vendored or umbrella parents) rather than "empty".
Note `if not res: continue` and `if res is None: continue` differ, and the first one
drops valid single-document renders. Expect 66 own-chart targets, 134 workloads
carrying Secret references, 141 references in total.


These were measured before this pass and are recorded elsewhere; the numbers
below are the current inventory so a future pass can start from them.

- `read-secret-from-env-var` **125 findings across 46 distinct workload names** (one
  row per Secret-bearing container, and a container repeats once per Secret it
  references, so rows outnumber workloads). Corrected split, measured with the method
  above: **120 references carry the secret value itself via `secretKeyRef`** and **21
  inject a whole Secret with `envFrom`** — 141 references over 54 containers — and **0
  are path-valued**. Of the **69 distinct Secret names** those reference, **65 are
  created by no chart in the repository**; only 4 are chart-owned (`harbor-trivy`,
  `monori-env`, `quality-check-grafana`, `remark42-env`). There is no secret-automation
  layer (see Corrections 2). Consequences, stated honestly:
  - The rule is firing on real secrets delivered the ordinary Kubernetes way, so it is
    **not** a false positive, and the per-workload fix (mount the Secret as a file and
    point the app at the file) requires per-application proof that a file-based path
    exists. `gatus` is the documented counter-example:
    `charts/uptime-kuma/charts/gatus/files/config.yaml:4` interpolates
    `${GATUS_DATABASE_URL}`, and `templates/workload.yaml:37` records that "the upstream
    binary offers no" file alternative. At least one workload cannot be converted.
  - There is **no suppression path for it.** `ci/quality/common.py:344` `classify()`
    returns `(numbered, [])` for any check other than `secrets`/`workflow`, so
    `ci/quality/secret-false-positives.json` cannot reach kube-linter findings, and
    `strict-policy.md:89` forbids inline suppressions. So this class is either fixed
    workload by workload or it stays blocking; "accept as debt" has no mechanism here.
  - It is heavily concentrated: `litellm` 17, `harbor` 12, `n8n` 12, `grafana` 10,
    `tavrik` 8 — **59 of the 125 rows, 47%, sit in those five Argo applications**.
    A per-workload conversion programme should start there, not spread evenly.
- `non-isolated-pod` **89**. Re-derived with the corrected method over 139 own-chart
  pods: **90 match no NetworkPolicy in their own render**, **7 match a policy whose
  `policyTypes` is exactly `[Ingress]`**, and 49 match some policy. The 89 findings and
  the 90-pod count differ because findings are attributed per container, not per pod.
  The earlier `92 / 7` split came from the broken 8-target pass; `7` happens to have
  been right.
  - Confirmed mechanically what the fix would cost: adding one `NetworkPolicy` with
    `policyTypes: [Ingress]` and `ingress: [{}]` removes the finding for the selected
    pod and adds **no** new finding (measured on `pr-agent-0`: `non-isolated-pod`
    dropped from 2 to 1, total findings 8 stayed 8). So the class is cheap to silence
    and that is exactly why it must not be silenced this way — an allow-all ingress
    policy satisfies the linter while isolating nothing. Any real policy needs the
    actual peer set per workload, which is a placement decision.
- `dangling-service` 16 (plus the 17th standalone-only diagnostic),
  `dangling-networkpolicy` 13, `dangling-servicemonitor` 2: cross-release and
  operator-managed targets. See `dangling-service-residuals.md`.
- `no-anti-affinity` 3: `cats`, `monitoring-service-probes`, `thanos-query`. All
  three are genuine - each renders 2 replicas with no `podAntiAffinity` - and all
  three pre-date this branch, so none of them is a side effect of the placeholder
  namespace. `monitoring-service-probes` and `thanos-query` already spread via
  `topologySpreadConstraints` with `whenUnsatisfiable: DoNotSchedule` per
  `476ebbd2e`, which kube-linter does not accept as anti-affinity. `charts/cats`
  is the one real gap and it is a one-word fix: its `topologySpreadConstraints`
  block renders with `whenUnsatisfiable: ScheduleAnyway`, the soft variant, so two
  `cats` replicas may share a node. Changing that value to `DoNotSchedule` would
  match the other two, but `charts/cats` is deployed (`deploy/argocd/apps/cats.yaml`,
  `selfHeal: true`, `enabled: false`) so it is a live placement change and is left
  for the owner. Silencing the
  rule means adding a redundant `podAntiAffinity` block, which is counter
  chasing against a documented placement design.
- `image-digest` 7: all seven are **missing** digests, none is a wrong one, and they are
  not all unresolvable for the same reason. My first pass lumped them together as
  "Harbor answers 401", and my second pass over-corrected the other way by calling Harbor
  anonymous (see the Harbor section for the actual mechanism). The actual split: two
  vendored bitnami defaults that reference a tag Bitnami deleted upstream (see the
  dead-bitnami-tags section), `authwall` which is a non-existent tag (see the Harbor
  section), `nvidia` where `nvcr.io` really does return `403 Forbidden` on the registry
  ping, and `vpn-transit` x2 which is `localhost/homelab/vpn-transit`, a node-local build
  artifact with no remote to resolve.
- `charts/litellm` Deployment namespace pin: metadata-only, and the only clean
  variant (pin the Deployment, or all three objects) needs
  `deploy/platform/litellm/fork/helm-tests-and-namespace.patch`, the byte-exact
  reversed-digest test and the render pin moved together. Pinning the main
  ServiceAccount alone is a measured regression: it adds
  `non-existent-service-account`. Confirmed again here, and still the reason it
  stays open. See `litellm-infra-manifest-followup.md`.
- `RELEASE_PEERS`: adding a peer to satisfy a cross-release `dangling-*` finding
  brings that peer's own findings with it. Injecting `grafana-mcp-0` into
  `monitoring-k3s-0` closes one `dangling-service` and adds
  `non-isolated-pod`, `env-value-from` and `read-secret-from-env-var`. It is not
  a free lever.

## Third pass: the seven rule classes nobody had audited

29 distinct rules make up the 762. These seven had no residual note at all. All
counts below are re-derived from renders, and each is dispositioned.

| rule | count | disposition |
| --- | --- | --- |
| `access-to-secrets` | 38 | 24 are one chart by design; rest are upstream operators |
| `privileged-ports` | 11 | 3 own-chart workloads on port 80; rest are upstream/public listeners |
| `drop-net-raw-capability` | 7 | intentional; the check ignores requirement, and reports 6 of 7 |
| `access-to-create-pods` | 3 | upstream (cert-manager, prometheus-operator, Rancher hook) |
| `sensitive-host-mounts` | 3 | node-exporter `/`, `/etc`, `/var/run`/procfs |
| `host-pid` | 1 | node-exporter, functional |
| `env-var-secret` | 1 | **false positive, proven** |

### `env-var-secret` on wiki-runtime is provably not a leak

The rule is `template: env-var` with parameters `name: (?i).*secret.*` and
`value: .+`. It matches on the variable **name** and fires on any non-empty
**value**; it does not read the value's meaning. The only repository-wide match
across all 66 own-chart targets is

```
WIKI_BOOTSTRAP_SECRET_FILE = /run/secrets/bootstrap/token
```

which is a mount path, backed by the `bootstrap` Secret volume mounted read-only
at `/run/secrets/bootstrap` (`deploy/wiki-runtime/chart/templates/deployment.yaml:118,157,214`).
No secret material crosses the environment.

Renaming the variable is not a free fix even though it is one line: the consumer
is inside the pinned wiki image, which is not in this repository, so the
environment name is an image contract that cannot be verified offline.

**Correction to this note's earlier wording.** The retracted `read-secret-from-env-var`
case *was* a path variable; the retraction removed only the claim that the rule
misfires. `WIKI_BOOTSTRAP_SECRET_FILE` appears **zero** times among the 125
`read-secret-from-env-var` findings because that rule requires
`valueFrom.secretKeyRef`/`envFrom.secretRef` and it is a plain `value:` — and
**one** time as `env-var-secret`, the rule that matches the name alone. The
"env vars hold paths" observation was true; the conclusion drawn from it about the
wrong rule was not.

### One finding is a harness artifact, not a duplicate object

`traefik-edge` contributes 24 of the 38 `access-to-secrets` findings, and every one
of them is reported under the same object name. `metadata.name` is **not**
colliding by accident: the render contains 24 distinct `Role` objects that share one
name across 24 different namespaces:

```
argocd automation blog cats cattle-system cattle-monitoring-system format-quorum
harbor identity img-proxy llm lms monori pr-agent remark42 socrat-bot socrat-home
syncthing umami venice-api uptime-kuma wiki wishlist traefik-edge
```

one per entry of `watchNamespaces` in `charts/traefik-edge/values.yaml`. Since the
harness attributes findings by object name, the class looks inflated 24x while
being one intentional RBAC shape. It is already scoped: the values file comment
says these are *"Frozen legacy discovery grants until the common public replica
takes ownership"*, and `docs/network/independent-ingress-canary-gates.md` holds
the owner gates for that migration. Narrowing them ahead of that migration is a
routing change, not a lint fix.

### `drop-net-raw-capability` is the rule to distrust, not the workloads

`x-ui` (`NET_ADMIN`, `NET_RAW`, hostNetwork) and the five `machine-socrat-*` netbird
peers (`NET_ADMIN`, `NET_RAW`, `BPF`, `runAsUser: 0`, hostNetwork) all declare
`drop: [ALL]` and then add exactly what node-local routing needs. The check
complains about NET_RAW regardless of whether it is required; for a WireGuard
forwarder that builds and inspects packets it is the workload. NetBird's posture is
already owner-reviewed in `docs/quality/checkpoints/netbird-manifest-review.md`.

### The eleven privileged-ports findings, with the real ports

The harness message deliberately drops the port (`charts.py` writes
`"<check>: <object> (rendered object; inspect locally)"` and hashes the
diagnostic into `context` instead of echoing it, so nothing secret can leak
through a report). Re-running kube-linter directly on each render recovers it:

| workload / container | port | pod/container securityContext |
| --- | --- | --- |
| `socrat-home` / nginx | 80 | **empty** |
| `netbird` / dashboard | 80 | **empty** |
| `netbird` / server | 80 | **empty** |
| `rancher` | 80, 443, 444 | vendored upstream chart |
| `traefik-edge` | 80, 443 (x2) | public listener |
| `vpn-transit` / relay | 443 | `drop: [all]` + `NET_BIND_SERVICE`, `runAsUser: 0` |
| `vpn-transit-rehearsal` / relay | 443 | same |

This corrects this note's first version, which claimed seven findings were
"correctly hardened" and named `x-ui` as one of the four actionable items.
`x-ui` maps **no** container port at all (hostNetwork), so it produces zero
`privileged-ports` findings; and `vpn-transit` is flagged *despite* being
hardened. That leaves 5 upstream or public-listener findings plus 3 own-chart
ones, not "4 actionable, 7 fine".

`x-ui` does still have a real hardening gap, just not a `privileged-ports` one:
it is the only container in the report with `capabilities.add` and **no** `drop`,
so it keeps the default capability set on top of `NET_ADMIN`/`NET_RAW`.

### The repo already fixes this eleven times, with a consistent recipe

Every other nginx in the repo is unprivileged and none of them is flagged:

```
public-web-grafana-proxy  public-web-kuma-proxy   img-proxy        litellm-branding
rustfs-console-http       rustfs-public-reader    public-web-rancher-proxy
public-web-syncthing-proxy monitoring-etcd-metrics password-self-service
socrat-telegram-relay
```

`containerPort: 8080`, `runAsUser: 101` (or `65532`), `drop: [ALL]`,
`add: None`, Service `port: 80 -> targetPort: 8080`. Notably `drop: ALL` with
**no** `NET_BIND_SERVICE` add — so `NET_BIND_SERVICE` is not this repo's pattern,
and `vpn-transit`'s use of it is what the lint finding is really flagging.

So the fix for `socrat-home` is a one-line chart edit (`service.targetPort: 80`
to `8080`, `charts/socrat-home/values.yaml:19`), **not** a securityContext patch,
and it needs no capability at all. It is still not offline-safe, because the
container port must equal what nginx in the image actually listens on:
`charts/socrat-home/values.yaml` pins
`harbor.socrat.alchemmist.xyz/homelab/socrat-home@sha256:41e26b08...` and its
Dockerfile is not in this repository, and the delivery path is unverifiable in
both directions: `deploy/socrat-home/` contains only `values.yaml`, and
`deploy/argocd/apps/socrat-home.yaml` has no `source:` at all, so the app is
owner-managed. `docs/observability/logging/nginx-access-logging.md:13` already
flags that chart's "external image" as needing source-level review.

### `netbird` dashboard has a documented upstream rootless image; `netbird` server does not

`netbirdio/dashboard` publishes every tag with a `-rootless` suffix that
"listens on port 8080, runs as UID 10001 by default, and supports OpenShift's
arbitrary UID when the container retains GID 0", and states "The rootless image
does not include Certbot or expose HTTPS. Terminate TLS at the ... Ingress, or
another reverse proxy." That is exactly this deployment: `LETSENCRYPT_DOMAIN=none`
is already set and TLS terminates at `netbird-edge-forwarder`. So
`netbirdio/dashboard:v2.96.0` to `v2.96.0-rootless` plus `containerPort: 8080`
is the documented fix, and the pin in `charts/netbird/values.yaml` is chart-side,
so it is editable here.

Two checks still gate it: upstream also says `NGINX_SSL_PORT` "changes the port
that Nginx listens to", which reads as the SSL listener, not the HTTP one, so the
8080 claim rests on the README rather than a config knob; and the pinned digest
`sha256:340b13c0...` has to be resolved for the `-rootless` tag before the
image-digest rule stays satisfied. Both are resolved below.

`netbird` `server` is different. `NB_PORT` exists, but the process is the
combined server whose port semantics are not documented per-subsystem, and its
`config.yaml` comes from **`secretName: netbird-runtime-pg`**, a runtime Secret
that is not in this repository. `deploy/netbird/values.yaml` therefore does not
contain the listening-port truth, and no offline change can assert it. That one
is genuinely owner-only.


### Digest pins: what was actually re-verified, and what an earlier pass got wrong

An earlier pass of this file claimed a clean sweep: "all 18 digest pins verified,
15 match, 3 are private", plus a `venice-api` index-versus-manifest false alarm that
the `linux/amd64` child descriptor resolved. **That account could not be reproduced
and is withdrawn.** Re-derived from `charts/*/values.yaml` and `deploy/*/*.yaml`, the
repo carries roughly **39 distinct digest-pinned images**, not 18, and only **two** of
them are on Harbor:

- `deploy/venice-api/values.yaml` -
  `harbor.socrat.alchemmist.xyz/homelab/venice-browser@sha256:10f6a5c1...`, which
  resolves as a manifest by digest (verified).
- `spi-triage/runtime@sha256:...`, which returns `unauthorized ... action: pull`, so it
  is unverifiable without a pull robot - not wrong, just private.

There is no `authwall@sha256:...` and no `traefik:3.6.2@sha256:...` pin anywhere in the
repo (`grep` for both is empty), and the `15/18`, `venice-api sha256:8e857ad8...` /
`sha256:614934b5...`, "4 platforms for `authwall:0.2.0`" and "`docker manifest inspect
--verbose`" details are all irreproducible: nothing in this repository or in a registry
response supports them. `authwall:0.2.0` is in fact a single-arch
`application/vnd.docker.distribution.manifest.v2+json` manifest with no index at all,
so the multi-arch story never applied to it.

What is safe to keep, and is independently true:

- The 7 `image-digest` findings are all **missing** digests (authwall, litellm's two
  vendored subcharts, nvidia, vpn-transit x2), never a wrong digest.
- `socrat-home@sha256:41e26b08...` resolves on `linux/amd64` (re-checked).
- Where a Harbor digest is pinned it resolves; the two Harbor pins above behave
  differently from each other only because they sit in different projects.

**Method note, kept because the trap is real even though this specific false alarm was
not.** `skopeo inspect --raw` returns a registry *reference*, and for a multi-arch image
that is the OCI image index, whose digest is not the platform digest a node runs. So a
digest audit has to resolve the platform child explicitly, or it will invent mismatches on
multi-arch images. Related, and this one was observed directly here: on an arm host,
`skopeo inspect` on a multi-arch image fails outright with `no image found in image index
for architecture "arm64"` unless `--override-arch amd64` is passed, which makes healthy
pins look unresolvable. The honest version of this section is therefore *what was checked
from this machine*, not a repo-wide clean bill of health.

### vpn-transit: port 443 is load-bearing, and the chart already knows it

I had `vpn-transit` written up as "uses port 443 despite being hardened", filed
as if it might be another port move. It is not movable, and the chart says so in
places the lint report cannot see.

The `relay` container binds 443 because it **is** the public front door for
`109.120.141.60`: the xray inbound in `files/moscow-local-front.json` listens on
`0.0.0.0:443`, the pod runs `hostNetwork: true` on `socrat-4`, and `private-dns`
points roughly twenty hostnames at that IP. Moving it to 8443 means moving every
client. Meanwhile the pod is already doing the thing `privileged-ports` is
usually a proxy for - `drop: [ALL]` with only `NET_BIND_SERVICE` added,
`readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `seccompProfile:
RuntimeDefault` - and the two remaining sharp edges, `runAsUser: 0` and
`imagePullPolicy: Never` from a `localhost/` build, are both documented in
`values.yaml` as fenced-owner constraints ("Do not change in the live Application
outside the fenced handoff window").

There is also a live conflict in the same release that argues for leaving it
alone: `deploy/public-web/shared-candidate/moscow-owner-service.yaml` publishes
`port: 443, targetPort: 10443`, i.e. a staged path that routes 443 through a
Service on a non-privileged target. So the repo simultaneously carries a
host-network root listener on 443 and a staged replacement that is not yet
cutover, with `legacyPortOwner: serving` selecting which one owns the port.
Editing the listener or the probe port while both exist risks two owners of the
same host port, which the chart warns about by name ("never start competing port
owners").

Disposition: `privileged-ports` on `vpn-transit/relay` is **accepted as-is**, not
deferred for lack of a fix. The finding is real, the port is required by external
clients, the compensating hardening is already present, and the repo has an
unfinished migration that would be the right moment to move the port. Disposition
here, revisit at cutover.

### Harbor access is per-project, and one pin is broken

Harbor's auth behaviour is easy to misread in both directions, so the mechanism is
worth recording exactly. An unauthenticated `GET /v2/` returns `401` with
`www-authenticate: Bearer realm=".../service/token",scope="repository:...:pull"`. The
token endpoint hands out a signed Bearer token for **any** requested scope, including a
repository that does not exist (`homelab/nope-does-not-exist` yields a 754-byte token),
and that token is refused with `401 unauthorized to access repository ... action: pull`
unless the project is actually readable. So neither "Harbor answers 401, everything is
blocked" nor "Harbor is anonymous" is correct: **`homelab` is pull-readable; the
`n8n`, `schoolbot`, `spi-triage` and `tavrik` projects are not** (each returns
`unauthorized to access repository ... action: pull`), which matches
`docs/platform/harbor/harbor.md` ("Both `homelab` and the default `library` project are
private", verified `anonymous /v2/ 401` plus a pull by a Pod using the pull robot). My
earlier note in this file said the opposite; this section is the corrected version. It
was rewritten after re-running the probe rather than by trusting the earlier note, and
the substantive conclusions below survived the correction.

Two results matter.

**`charts/authwall` pins a tag that does not exist.** The values file says
`harbor.socrat.alchemmist.xyz/homelab/authwall:0.2.1`. The registry reports
`unknown: artifact homelab/authwall:0.2.1 not found`, and the only tag published
for that repository is `0.2.0`, whose linux/amd64 manifest is
`sha256:f9aef71fd0ead8fc242104c5a039d16ab4bff7fc33ab2d2e76e18e0123727623`. This
is not a lint complaint, it is a deploy bug: whatever is running the image was
built and pushed under a different tag than the chart asks for, so a fresh node
or a re-pull cannot fetch it today.

I am deliberately not "fixing" this to `0.2.0`. `0.2.0` and `0.2.1` are different
builds, and PR #872 already established that the authwall image is under a
fixture-pin constraint; silently moving the chart back a version to make a check
go green is exactly the kind of change that turns a loud failure into a quiet
one. The owner has to say which is real: retag the current build as `0.2.1`, or
confirm `0.2.0` is what should ship and then pin
`0.2.0@sha256:f9aef71f...` in the same commit.

Two registry facts behind that choice, both re-checked: `0.2.1` is absent, not merely
unparsable (`skopeo inspect` on `:0.2.1` and on `:latest` both return
`unknown: artifact ... not found`), and `skopeo list-tags` for this repository returns
exactly one tag, `0.2.0`. So no existing tag satisfies the constraint and the choice is
real. Note also that the only reachable authwall image is single-arch (see the digest
section above), whereas `docs/platform/harbor/harbor.md` requires first-party images to
carry `linux/amd64` and `linux/arm64` under one tag; a re-push is what brings that back in
line. The decision still needs an owner.

**Correction to the framing above, found while writing this up.** The live probe
shows the running authwall answers on `/authwall` (a `302` the application itself
emits, `Location: ...?next=/authwall/`, i.e. `PREFIX = "/authwall"`) while
`/wallpapers` returns `404` from authentik itself (`server: uvicorn`,
`x-powered-by: authentik`) - and the authwall container is stdlib `http.server`,
with banner `BaseHTTP/0.6`, so that 404 cannot be it. There is also **no** `deploy/argocd/apps/authwall.yaml`: the chart has no GitOps consumer.
So this is not a one-line pin fix; `charts/authwall` is a drifted, non-deployed
chart, and `deploy/public-web/file-runtime/README.md` already instructs not to
migrate the path or its application. See
[authwall-pin-and-route-drift.md](authwall-pin-and-route-drift.md) for the full
evidence and why neither candidate pin is safe to choose from source alone.

`nvcr.io` genuinely is blocked: `403 Forbidden` on the ping, so
`nvidia/k8s-device-plugin:v0.20.2` still needs an API key. That one stays where
it was.

### `socrat-home`: the port-80 fix I proposed is not possible from chart side

I had recorded this as "likely a one-line `service.targetPort` change, pending
image verification". The verification says no, and the reason is worth writing
down because it is not obvious from any file in the repository.

`skopeo` resolves this digest with the credentials it already has access to (see the
Harbor section for how Harbor's token endpoint actually behaves). Reading the pinned
config and every one of the 9 layers of
`harbor.socrat.alchemmist.xyz/homelab/socrat-home@sha256:41e26b08...` (the digest
the values file already carries) gives:

```
etc/nginx/nginx.conf:      user  nginx;          # root master, drops to nginx
etc/nginx/conf.d/default.conf:  listen  80;      # layer 1, no later layer overrides it
```

So nginx really does listen on 80, and the container still needs a root master to
bind it. But the fix I proposed cannot work. The chart mounts only
`/etc/nginx/conf.d/00-access-logging.conf` and four static assets, every one of
them `readOnly: true` with a `subPath` - so there is no way to override
`default.conf`, and even if the mount were writable, nginx binds `listen 80` from
the baked config before it reads anything the chart controls. Setting
`service.targetPort: 8080` would not move the listen port; it would repoint the
Service and the readiness probe at a socket nothing is bound to. That is the same
silent-breakage shape as netbird, caught here before anyone shipped it.

`privileged-ports` on `socrat-home` is therefore **not fixable in the manifests at
all** in this repository. It needs either a rebuilt image (nginx listening 8080
with a non-root `user`/`pid`, i.e. the same shape as the netbird `-rootless`
variant, which upstream ships and this one does not) or an accepted disposition.
Building the image is a container-build decision, not a chart edit, so it is not
mine to make.

One correction to the note above: `deny-cluster-signup` is the *only* barrier for
netbird precisely because netbird has a writable-config-free image with a rootless
variant published. socrat-home has neither the variant nor a writable config
mount, which is why two findings that both read "container uses port 80" land in
different buckets: netbird is a five-file coordinated change, socrat-home is not
fixable from source at all.

### Why the netbird dashboard fix is not a one-line change

The `-rootless` swap verifies cleanly against the **actually deployed** tag
(`deploy/netbird/values.yaml` pins `v2.98.0`, not the `v2.96.0` in the chart
defaults; the rootless digest is `sha256:717f1cfb...`, and inspecting that image
directly gives `USER 10001:0`, `EXPOSE 8080/tcp`, `-g pid /tmp/nginx.pid`, a
final layer whose `default.conf` says `listen 8080 default_server`, and a
`rootless.conf` that relocates every temp path to `/tmp/nginx/`). Applying it in
`deploy/netbird/values.yaml` alone takes the gate from 762 to **761** and clears
the `dashboard` privileged-ports finding.

It is still wrong to ship that, because one render in isolation hides a
cross-object dependency. `deny-cluster-signup` in the same release has
`podSelector: {}` — it selects **every** pod in `netbird-pilot`, dashboard
included — and its only allowed ingress ports are **80** and 9000. Moving the
container to 8080 without widening that policy makes the dashboard unreachable
with no error anywhere: the Service still resolves, kube-linter goes quiet, and
the readiness probe is the only thing that would notice.

A sweep over all 72 renders shows this is the only such trap in the repository:
`deny-cluster-signup` is the single `NetworkPolicy` with an empty `podSelector`,
and no policy selects `socrat-home` pods at all. So the two findings that look
identical are not equally safe, and the port-80 class cannot be dispositioned by
counting findings.

A complete netbird change touches five places, and three of them are outside the
linted render:

| file | what must change | verified? |
| --- | --- | --- |
| `deploy/netbird/values.yaml` | tag + digest, `containerPort`, probe port | yes, gate drops to 761 |
| `deploy/netbird/values.yaml` | `deny-cluster-signup` allowed port 80 to 8080 | derived here |
| `deploy/netbird/images.lock.json` | `dashboard` tag/digest + both per-platform digests | digests fetched |
| `scripts/netbird-pilot.py:515,534,568` | hardcoded port 80 in the shared server+dashboard loop | not changed |
| `scripts/netbird-public-entry.py:50,83,96` | Service/endpoint port 80 | not changed |

The pilot is why a values-only edit is unsafe to leave on its own: it regenerates
the same `dashboard` object from `image("dashboard")` and a literal `80`, so the
two paths drift the moment only one is updated. That is also why `netbird/server`
cannot be fixed the same way even though it shares the loop - `server` is a Go
process whose listening port lives in the `netbird-runtime-pg` Secret, so it has
no chart-side answer at all.

This is a real, verifiable, owner-sized change with a live restart in it, so it
stays unshipped here: it needs the `deny-cluster-signup` widening reviewed at the
same time as the port move, which is a routing decision about who may reach the
dashboard, not a lint cleanup.

### Test baseline, so this branch's blast radius is provable

Full suite at HEAD, and at merge-base `11974025c`, both runs, identical:
**35 failed, 4026 passed, 18 skipped, 4 errors**, 38 `FAILED`/`ERROR` lines with an
empty set-difference in both directions. None of these 13 commits breaks a test
that passed before them; the 35 failures and 4 errors are the repository's own
baseline.

Getting a number I could state took three attempts, and each intermediate answer
was wrong in a way worth writing down.

Default ordering is randomized, so two runs of the *same* tree disagreed: the
merge-base alone swapped `test_ansible_quality_policy` (risky-shell-pipe,
syntax-check), `test_manual_ssh_user` (missing-inputs) and `test_private_dns`
(ansible-accepts) for `test_quality_system` (native-producer-payload) between
consecutive runs. Diffing a randomized branch run against a randomized base run
therefore reported three failures added and one removed, all of it fictional.

Fixing the order with `-p no:randomly` made each tree individually reproducible,
but the first comparison still disagreed with itself, because the two trees were
measured at different times rather than paired. Re-running them alternately,
base and branch twice each, gave stable per-tree results and an empty difference -
and also corrected the count from 36 to 35, since a non-paired run had been
compared against a stale capture.

So the rule for any future "these failures are pre-existing" claim is: fixed test
order **and** a paired same-session base run. Order alone removes most of the
noise; without pairing, the residual difference is measurement drift, not the
change.

### Addendum: a pre-existing CI break blocks the PR anyway

Rebased onto `2af601aa0`, the counts above become **35 failed, 4043 passed** once
main's `tests/fast/test_voter_cycle.py` lands. The rebase also exposed a different kind
of pre-existing problem: Quality Graph failed Q000 with 46 errors in
`tests/medium/vpn/test_vpn_transit_failover.py`.

Same investigation, same verdict of "not ours" - the branch never touches that file,
a clean `origin/main` checkout reproduces all 46 through the repo's own
`check_q000_d300`, the file's history puts them in `11974025c` whose parent
`1996748fc` is clean, and `origin/main`'s own check-runs report the check as
`completed/failure`. So main is red on its own account.

Fixed it here regardless, because a PR cannot go green while main is broken, and for
a CI break "not mine" is a diagnosis rather than a delivery state. The safety proof is
the part worth copying: ruff's autofix touched 17 lines in one test, and the full
`ast.dump` of the file is byte-identical before and after, while mapping single quotes
to double quotes on each changed line leaves zero residual differences and the line
count stays 1282. A quote-only edit proven at the syntax-tree level cannot change what
the voter readmission assertions assert. Measured on the rebased tree, same session,
fixed order: **35 failed, 4043 passed** both before and after, so the change is
test-neutral against the baseline; the file's own 89 tests pass; `strict_guard` still
reports `suppressions=0`, so nothing was silenced to get Q000 green; and the manifests
gate is unchanged at 762.

The distinction between the two classes matters for what to do about them. The 35 test
failures are a baseline this branch is measured against and not charged with. The Q000
break was a gate that blocked this PR regardless of authorship, so it had to be
repaired even though it was inherited.

### The single `readiness-port` finding is blocked by a test, not by effort

`make manifests` carries exactly one `kube-linter-readiness-port` finding, on
`traefik-moscow/moscow-direct-owner`: "container \"direct\" does not expose port 443
for the TCPSocket". The one-line fix is prohibited by `tests/fast/test_moscow_direct_pair.py`,
which asserts `"ports" not in c` for `parked`, `mesh` and `public` (line 103) and
`"ports" not in container` for the pair-check pod (line 19). Proven both ways: adding
`ports: [{containerPort: 443}]` drops the finding to 0 and fails that test in the same
run. The container is `hostNetwork` and binds explicit host addresses via
`--entrypoints.*` arguments, so a `containerPort` would describe a port the pod does
not own. `docs/network/vpn-egress/watchdog.md:26` already treats this probe as knowingly
weak ("a pod can look ready because a host-network probe sees the native listener:
readiness alone is not acceptance"), with `moscow-direct-socket-check` and
`moscow-direct-pair-check` as the real acceptance path. Accepted as-is;
see [traefik-moscow-readiness-port.md](traefik-moscow-readiness-port.md).

## Gate state

`make manifests` at `11974025c` with the defaults-target namespace change:
**72 targets, 762 blocking findings**. `use-namespace` is 3. `docs-language`
517 targets, 0 blocking findings. Test selection for
`chart or manifest or quality or namespace or render`: 680 passed; one failure
(`test_netbird_host_router`) and one collection error reproduce on clean
`origin/main` in this sandbox and are unrelated to manifests.

### The 50 unset-CPU/memory findings are owned by an admission policy, not the charts

`kube-linter-unset-cpu-requirements` and `kube-linter-unset-memory-requirements` are
the largest un-dispositioned pair in the report: 50 findings, 21 distinct workloads.
They are the only large class in this sweep that is *not* a false positive and also not
chart-fixable, and the reason is structural.

`ci/quality/charts.py` lints the `helm template` output, which is the object as it
exists **before admission**. Resource budgets in this cluster are not applied by charts.
`ansible/roles/container_resource_policy/templates/resource-policy.yaml.j2` installs a
`MutatingAdmissionPolicy` on `pods`/`CREATE` whose binding
(`resource-policy-binding.yaml.j2`) carries no `matchResources`, `namespaceSelector` or
`objectSelector` at all, so it matches every namespaced Pod. The
`ApplyConfiguration` mutation writes `requests` and `limits` for every entry of
`containers` *and* `initContainers`; containers not named in a profile fall back to the
role defaults `cpu: 10m`, `memory: 32Mi`, `limits.memory: 1Gi` with the CPU limit
dropped. `ansible/vars/container-resources.yml` holds 65 measured per-container profiles
that override those.

Three measurements, all in `docs/quality/unset-resource-requirements-admission-policy.md`:

- The `umami` Deployment as charted yields `unset-cpu-requirements` and
  `unset-memory-requirements`; the identical Deployment carrying the role defaults yields
  zero. Re-run with the project config, not the linter default set.
- `check_profiles.py` already tests this contract: for every profile it submits a
  `--dry-run=server` Pod containing a deliberately resource-less `unprofiled` container
  and `_verify_unprofiled_fallback()` fails the role run unless admission injected
  positive requests and limits and dropped the CPU limit. `main()` additionally refuses
  to activate any profile with no live owner to probe.
- The checks read less than they appear to. The memory diagnostic is literally *"has
  memory limit 0"*, so an unset memory *request* is not flagged, and neither is the
  deliberately absent `limits.cpu`. The fallback supplies exactly the two fields the two
  checks read.

So the report is measuring a pre-admission render, and no Pod in this cluster is
scheduled with a zero CPU request. Editing `charts/monori`, `charts/umami`,
`charts/remark42`, `charts/wishlist`, `charts/spi-triage` and the litellm hooks to add
`resources:` would replace one cluster-wide authority with six per-chart guesses, would
need the measured floors that `docs/quality/monori-manifest-residuals.md` already demands
for the single pinned node those workloads sit on, and would set CPU limits that
admission deletes on the next Pod creation — `removeCpuLimit: true` covers 75 of the 79
profiled containers, and the unprofiled fallback drops the CPU limit outright. That is a
new divergence, not a fix.

The genuinely open residue is narrower than the headline: profile matching is by
namespace plus controller kind plus controller name, so a `Job` can never match a
`ReplicaSet` pattern. The `format-quorum` and `litellm-branding` gate Jobs, and the
rancher `pre-upgrade`/`post-delete` hook Pods, are covered only at the generic floor
rather than a measured budget. `quality-check-grafana`, `quality-check-postgresql` and
`quality-check-redis-*` come from `default_targets()` rendering vendored subcharts that
are never deployed.

No finding is suppressed here and the count stays at 762; changing how the harness
attributes a pre-admission render would move a CI metric, which the source-boundary
checkpoint puts outside this sweep.

### The dead-bitnami-tags row in the gate is a defaults-path artifact, and the repo already fixed it

Two of the seven `image-digest` findings are `charts/litellm/charts/postgresql` and
`charts/litellm/charts/redis` (x2). Both render a tag that no longer exists anywhere:

```console
$ skopeo inspect --override-os linux --override-arch amd64 \
    docker://bitnami/postgresql:16.2.0-debian-12-r6
reading manifest ...: manifest unknown
$ curl -s https://hub.docker.com/v2/repositories/bitnami/postgresql/tags/16.2.0-debian-12-r6
{"message":"httperror 404: tag '16.2.0-debian-12-r6' not found", ...}
```

That is an authoritative 404 from Docker Hub, not a network restriction, and it is
upstream behaviour: Bitnami retired the versioned tags under `docker.io/bitnami` on 29
September 2025 and moved the archived builds to `docker.io/bitnamilegacy`, leaving only a
floating `latest` behind. `bitnami/redis:7.2.4-debian-12-r9`, `bitnami/os-shell:12-debian-12-r16`
and `bitnami/kafka:3-debian-12-r0` 404 the same way while `:latest` still resolves — the
signature of the catalog change rather than a typo.

I nearly filed this as a live ImagePullBackOff bug and then as a fix. Both readings are
wrong, and checking is cheap:

1. **The deployed render contains no bundled database at all.**
   `deploy/platform/litellm/values.yaml` sets `db.deployStandalone: false` (Postgres comes
   from `pg-common-rw.postgres.svc.cluster.local`) and `redis.enabled: false`. Both
   subcharts are conditional in `charts/litellm/Chart.yaml` (`condition:
   db.deployStandalone`, `condition: redis.enabled`). Rendering the two real targets
   `litellm-0` and `litellm-infra-0` through the harness's own `render()` yields **zero
   StatefulSets**. The dead tags are unreachable from production.
2. **The fix already exists, with tests.** `charts/litellm/values.yaml` overrides the
   subchart image repositories to `bitnamilegacy/postgresql:16.2.0-debian-12-r6`,
   `bitnamilegacy/os-shell:12-debian-12-r16`, `bitnamilegacy/postgres-exporter` and
   `bitnamilegacy/kubectl`, and `charts/litellm/tests/bundled_db_images_tests.yaml`
   asserts each rendered image string *and* refuses to render an unpinned Postgres tag,
   with a documented reason: a newer major against an existing data directory is
   unrecoverable in place. `charts/litellm/README.md` documents the catalog change too.

So the finding is a **vendor-internal default** that no Argo CD Application selects, while
the parent chart already carries the correct override. Editing
`charts/litellm/charts/{postgresql,redis}/values.yaml` to chase the gate count would mean
hand-editing vendored upstream chart internals that `helm dependency` would overwrite on
the next `Chart.lock` bump, duplicating an override that already lives in the right place.
It closes a lint row by adding a maintenance liability.

The residual that *is* real is small and specific: if an operator ever flips
`db.deployStandalone` or `redis.enabled` outside the parent override path (for example
rendering a subchart standalone, which is exactly what the `defaults-*` targets do), the
subchart's own default is the dead one. That is already mitigated for the supported path
by the parent override and by the tag-pinning guard test. Verified digest values, should
the owner want the subchart defaults pinned as well: `bitnamilegacy/postgresql:
16.2.0-debian-12-r6` is `sha256:ea55532b6f75afbc97f617d91ec5efae17609c8eb825a31845fa9cb9e4aa13e1`
and `bitnamilegacy/redis:7.2.4-debian-12-r9` is
`sha256:c1843bcdb2f413d2aff67adbaf482082673cd40ec602fa9fefad74ec685cb813`; for both, the
OCI index digest equals the `linux/amd64` child digest reported by `skopeo inspect
--override-os linux --override-arch amd64`, which is the value a kubelet on an amd64 node
resolves to.
