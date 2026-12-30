# Cross-render workload contract sweep

> Historical record: the `make manifests` gate was removed in 51a1fb2. Counts, findings and commands below predate that removal and are not runnable today; the remaining offline checks are `python -m ci.quality.charts --schema-inventory` and the focused tests named in each note.


## Why

A chart can pass every static gate, pass `kube-linter`, and still wire a Service to
pods that do not exist, point a probe at a port no container opens, or read a
ConfigMap key its own templates never emit. Each of those is a real runtime bug
that the existing checks cannot see, because they judge one object at a time
instead of the pair.

This sweep closes that gap the same way the private-gateway probe bug was found:
render the same chart under several value combinations and compare the objects
to each other.

## Method

Pinned tools from `ci/quality/tools.lock.json`, installed into `.quality-tools/bin`
(kube-linter 0.8.3, kubeconform 0.8.0) with Helm 4.3.2. Baseline is `origin/main`
at `0d7be6444`; `make manifests` there reproduces **72 targets, 777 blocking
findings**, and the report reproduces byte-for-byte on a second run. (The sweep
itself was first run at the earlier baseline `cc5d43919`, which measures the same
777; the two differ only in `uv.lock` and
`deploy/openhands/integration/mcp/package-lock.json`, neither of which is a
rendered Kubernetes manifest, so the finding count is identical on both.)

Every non-vendored first-party chart (47) was rendered in:

1. chart defaults (the deployed mode for the many charts with no `deploy/<name>/values.yaml`);
2. the deployed values file, where one exists;
3. each `{{ if .Values.<path> }}` toggle set to both `true` and `false`.

Four contracts were then checked **across** the rendered objects:

- Service `spec.selector` matches at least one pod template in the same render;
- Service `targetPort` (named or numeric) exists on those pods' `containerPort`s;
- every probe port exists on a `containerPort` in the same pod;
- every `configMapKeyRef` / `secretKeyRef` / volume `items[].key` that names an
  object the chart itself produces also names a key that chart actually emits —
  including "consumed in some modes, never produced in any mode".

The detectors were validated by mutation before being trusted, because a sweep
that silently matches nothing is worse than no sweep: renaming a produced Secret
key (`harbor` `JOBSERVICE_SECRET`), breaking a Service selector, and breaking a
named and a numeric `targetPort` (`wishlist`) were each injected and each caught,
and every chart reported clean again after restore.

## Result: no first-party workload contract bug

No Service selects pods that another part of the same chart does not create, no
probe or `targetPort` points at a port that is not open, and no in-chart
ConfigMap/Secret key is read without being written. The sweep is recorded as a
**clean** result, which is the point of running it: the absence of this bug class
is now evidenced rather than assumed.

Findings that the sweep reported and that were then resolved as *not* bugs:

- **`ENVFROM-MISSING` / `VOL-MISSING`** (11 charts — authentik, authwall, harbor,
  monori, n8n, netbird, open-webui, openhands, spi-triage, tavrik, umami,
  wishlist). Every case names an object created outside the chart: Postgres CA
  bundles (`pg-common-ca`, `pg-critical-ca`, `tavrik-db-ca`) and runtime Secrets
  that are provisioned out of band. There is no ExternalSecret or SOPS layer in
  this repo, so chart-side absence is the designed state, not a defect.
- **`vpn-transit podRehearsal=true`** reports `targetPort` 80/32053/32083/32084/
  32085/32086 against a container that only declares 443. The rehearsal pod runs
  sing-box bound with `listen: 0.0.0.0` on a comma-joined port list from its
  ConfigMap, so it genuinely serves those ports; Kubernetes `containerPort` is
  advisory and does not filter traffic. Unreachable-port claims would be bugs;
  this one is the declared protocol config. Not changed.
- **`venice-api browserCandidate.serveApi=true` without `.enabled=true`**, and
  **`spi-triage maintenanceIngressPaused=true` on its own**, both render a Service
  whose selector matches no pod. In each case the deployed combination is
  consistent (`enabled: true` + `serveApi: true` yields the browser Deployment;
  `maintenanceIngressPaused: false` + `workerReplicas: 1`), and a test asserts the
  deployed state
  (`tests/medium/test_vm105_stateful_batch.py::test_no_paused_ingress_or_zero_replica_left_in_final_sources`).
  Each toggle has a required partner rather than an independent contract.

  `maintenanceIngressPaused: true` is worth naming anyway, because it is the one
  place where "selector matches nothing" is the intended meaning: it is how the
  chart expresses "route to nothing", and `scripts/vm105-spi-idle-handoff.py`
  applies and removes exactly this selector key by hand during the VM105 handoff.
  It is safe only because `workerReplicas` is committed to `0` in the same commit
  (publishing a paused selector with pods running would silently drop all traffic
  under `selfHeal: true`). `replicas` is never set to `0` in
  `charts/spi-triage/values.yaml`, so nothing in-tree renders that combination —
  the pairing is an out-of-band operator discipline, not a chart invariant.
  Recorded here so it is not mistaken for an unguarded footgun; the chart does not
  enforce the pairing today.
- **`RENDER-FAIL` entries** for `cert-manager`, `traefik-edge`,
  `traefik-moscow`, `syncthing`, `vllm`, `tavrik`, `n8n`, `x-ui`, `blog`, `cats`
  and others are mostly correct behaviour: `fail`/`required` guards that refuse
  unsafe half-configurations ("cannot publish unstaged NL TCP", "publicDataIngress
  requires the managed public catalog", "Service VPN requires scoped ..."), plus
  values-schema rejections and `toYaml`-on-scalar errors from pushing a *structural*
  key to `true`/`false`, which is not a mode anyone deploys. These are the chart
  refusing bad input, which is the opposite of the bug class being hunted.

## One real interface note, deliberately not "fixed"

`charts/openhands/templates/scoped-publisher.yaml` emits
`image: {{ .Values.image.repository }}:{{ .Values.image.tag }}`, and
`charts/openhands/values.yaml` ships `tag` **commented out**. Rendering the chart
with `monoriPublisher=true` and no tag produces
`image: ghcr.io/openhands/agent-canvas:` — a trailing colon that makes the whole
document fail YAML parsing ("mapping values are not allowed in this context"),
rather than a clean template error. Deployed values pin `tag: 1.43.0@sha256:...`,
so the shipped path is fine and there is no finding to fix.

It is **not** worth tightening, and this is the reason worth recording: the
upstream image has no `:latest`, so a default tag would silently select a moving
build and defeat the repo's digest-pin policy. The only correct tightening is to
`required` the tag when `monoriPublisher` is on, which trades a confusing parse
error for a clearer one without changing any deployed behaviour. Left alone; noted
so the next reader does not file it as a new discovery.

## Not changed

No chart, values, CI config, credential or cluster object was modified by this
sweep. `git status` is clean and the baseline report still reads 777.
