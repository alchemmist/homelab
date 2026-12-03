# Wiki runtime manifest findings: residual decisions

The offline manifest audit reports nine blocking findings for the rendered
`wiki-runtime-wiki` release (`deploy/argocd/apps/wiki-runtime.yaml`, source
`deploy/wiki-runtime/chart`): `no-read-only-root-fs` ×3, `use-namespace` ×2,
`env-var-secret`, `non-isolated-pod`, `unset-cpu-requirements`, and
`unset-memory-requirements`. This note is a source/render review only. No
runtime behavior, data gate, credential delivery, or network access was changed
to produce it, and no finding is suppressed, waived, or claimed green.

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
- **`use-namespace` ×2.** Two rendered objects omit an explicit
  `metadata.namespace`, relying on the Application destination (`wiki`) and
  Helm's release namespace. Pinning the namespace on those objects is safe only
  once a render test pins the destination; the change itself is a two-line
  template edit. It is left open rather than applied blind because no offline
  test currently asserts the destination namespace for this chart.
- **`non-isolated-pod`.** The release ships no NetworkPolicy, so the workload
  is treated as non-isolated. Do not add a default-deny or guessed-peer policy.
  A reviewed policy needs the edge/Traefik ingress path, the Postgres egress on
  the `wiki-postgres` path, the Git remote egress, DNS, and any OIDC issuer
  egress, plus positive/negative tests in a disposable environment.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (writable paths with sealed
roots, measured resource floors, the narrowed gate credential, the namespace
pin, or network allow/deny). The `require-existing-wiki` gate must pass in
every such check. No production rollout or cluster operation is part of this
review.
