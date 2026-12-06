# Wiki runtime manifest findings: residual decisions

The offline manifest audit reports seven blocking findings for the rendered
`wiki-runtime-wiki` release (`deploy/argocd/apps/wiki-runtime.yaml`, source
`deploy/wiki-runtime/chart`): `no-read-only-root-fs` ×3, `env-var-secret`,
`non-isolated-pod`, `unset-cpu-requirements`, and `unset-memory-requirements`.
Two `use-namespace` findings that used to sit on this list are now closed; see
"Closed: the namespace is asserted, not assumed" below. This note is a
source/render review only. No runtime behavior, data gate, credential delivery,
or network access was changed to produce it, and no finding is suppressed, waived,
or claimed green.

## Contracts this review preserves

- **Hardened pod baseline.** The pod disables ServiceAccount token automount
  and pins UID/GID 1000 with `runAsNonRoot` and `fsGroup`; the main `wiki`
  container drops all capabilities, runs non-privilege-escalating, and serves
  `/healthz` readiness and liveness probes. The `preserve-native-oidc` init container is likewise
  hardened with explicit small resource bounds. These are already correct.
- **Data gate.** `require-existing-wiki` fails closed unless the accounts store
  (Postgres `schema_version` + enabled admin, or the SQLite magic header) and
  the publication tree (`repository/.git`, `live/current`) exist. Deliberate;
  not a lint target.
- **File-based secrets.** The observer-membership token, bootstrap token, and
  Git SSH key are delivered as read-only Secret volume mounts referenced by
  `*_FILE`-style paths. That is the migration target other charts still lack.

## Why the remaining findings stay open

- **`no-read-only-root-fs` ×3.** The `wiki` main container and both conditional
  init containers (`preserve-native-oidc`, `require-existing-wiki`) still run
  with a writable root. `preserve-native-oidc` writes the copied `oidc.py` into
  the `observer-native` emptyDir, and the main container builds/publishes the
  site under the mounted `/data` volumes. Before sealing any root, enumerate
  every path the pinned image actually writes (publish scratch, cache, uploads,
  `__pycache__` suppression) and mount explicit writable volumes for exactly
  those, then require a candidate render plus a disposable positive/negative
  write and restart check. No mount is added speculatively.
- **`unset-cpu-requirements` and `unset-memory-requirements`.** The deployed
  values set `requests: {cpu: 100m, memory: 256Mi}` and `limits: {memory: 1Gi}`
  but omit a CPU limit. Requests/limits change scheduling and throttle
  behavior; whether the wiki build/publish path needs a CPU ceiling — and what
  value — needs measured floors from a representative publication run on the
  pinned image, not an assumed number.
- **`env-var-secret`.** The `require-existing-wiki` gate consumes the whole
  `wiki-postgres` Secret through `envFrom` for its one database assertion, so
  every key lands in the environment of a container that needs exactly one.
  Narrowing it to the single `WIKI_DATABASE_URL` `secretKeyRef` is the intended
  fix, but it changes what the init container sees; verify the gate script
  reads no other key, then re-run the gate in a disposable environment before
  making the change.
- **`non-isolated-pod`.** The release ships no NetworkPolicy, so the workload
  is treated as non-isolated. Do not add a default-deny or guessed-peer policy.
  A reviewed policy needs the edge/Traefik ingress path, the Postgres egress on
  the `wiki-postgres` path, the Git remote egress, DNS, and any OIDC issuer
  egress, plus positive/negative tests in a disposable environment.

## Closed: the namespace is asserted, not assumed

`use-namespace` ×2 is closed. Every template in the chart now states
`metadata.namespace: {{ .Release.Namespace | quote }}` instead of leaving the
field off and letting the Application destination fill it in. The rendered value
is unchanged — the release still lands in `wiki` — so this asserts an existing
fact rather than repointing anything.

This is the same conclusion `a7a49e4a0` reached for the render path, which
switched `tests/medium/test_public_wiki_selection.py` from a hardcoded `-n wiki` to
reading `destination.namespace`. That commit proved the destination is the
authority worth binding; the chart templates just had not caught up.

Two facts made this non-mechanical, and both are now pinned by
`tests/medium/test_wiki_namespace_pinning.py`:

- **Half-pinning is worse than not pinning.** Adding the namespace to only the
  Ingress and Service closed one finding and opened a `dangling-service`, net
  zero: kube-linter's cross-object resolver then could not pair the namespaced
  Service with the namespace-free Pod template. The whole chart has to be
  consistent, so all six rendered objects and the conditionally rendered static
  and observer-membership ConfigMaps carry the field. The test asserts the
  object count and per-kind tally, so a new template cannot dodge the assertion
  by staying namespace-free.
- **`closed_root_owners` tolerated the omission in one direction only.** Its
  admission predicate used `.get("namespace", ns if wiki else None)`: a missing
  namespace was accepted for `wiki` and rejected for every other owner. Adding
  the field satisfies the same predicate, so admission is unaffected — verified
  with `python -m ci.quality.closed_root_owners --check`.

Three guards had to be refreshed in the same commit, each by its own documented
procedure, and each records the delta instead of silently absorbing it:

- `services/public_entry/routes/wiki.py` binds the full render. Its digest moved
  from `6894119a…` to `c7536ee6…`. The delta is exactly the six namespace fields
  plus the `checksum/config`, `checksum/observer-membership` and `checksum/static`
  annotations on the Deployment, which hash the ConfigMap templates the namespaces
  were added to. The object set, kinds, names, images, ports, labels, replica
  counts and every other annotation are unchanged.
- `deploy/contracts/vendors.json` hash-locks this tree. The seven template digests
  were updated, `reviewedCommit` now names `a7a49e4a0` as the review source, and
  `provenanceNote` records the pre-edit template digests and the single-line
  nature of each edit. The tree stays a reviewed local chart mirror; nothing here
  claims upstream provenance.
- The chart is also excluded from the Python gates by that same contract, so the
  template edit itself cannot introduce lint findings.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (writable paths with sealed
roots, measured resource floors, or the narrowed gate credential). The
`require-existing-wiki` gate must pass in every such check. No production
rollout or cluster operation is part of this review.
