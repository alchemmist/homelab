# Format Quorum manifest findings: residual decisions

The offline manifest audit reports nine blocking findings for the rendered
`format-quorum` Deployment (`deploy/argocd/apps/format-quorum.yaml`, source
`charts/format-quorum`): `run-as-non-root` ×2, `no-read-only-root-fs` ×2,
`no-liveness-probe`, `no-readiness-probe`, `non-isolated-pod`,
`unset-cpu-requirements`, and `unset-memory-requirements`. This note is a
source/render review only. No workload contract, data gate, storage mount, or
network access was changed to produce it, and no finding is suppressed, waived,
or claimed green.

## Contracts this review preserves

- **Identity plumbing that already exists.** The chart ships its own
  release-named ServiceAccount and the pod sets `automountServiceAccountToken:
  false`, so there is no default-ServiceAccount finding here to begin with; do
  not re-add token automount.
- **Handoff gate.** `require-existing-format-data` fails closed unless every
  persisted tree (`/app/clang_versions`, `/app/tests`, `/app/config_history`)
  carries its `.homelab-handoff-ready` marker, mounting all of them read-only
  for the check. Deliberate; not a lint target, and it must keep passing in any
  later change.
- **Single-writer storage discipline.** `Recreate` rollout strategy and
  PVC-backed persistence per tree; the main container mounts those PVCs
  read-write because it writes analysis history. Any future hardening must
  preserve exactly those writes and nothing more.
- **Bounded memory.** Values set memory request 256Mi and memory limit 1Gi, so
  the workload cannot exhaust the node; only the CPU side is open.

## Residual decisions — not approved by this change

- **`run-as-non-root` ×2 (main container and init container).** The pod asserts
  no `runAsUser`/`runAsNonRoot`, and the image is Harbor-pulled by digest with
  pull secrets, so the chart cannot see which UID the entrypoint expects or
  whether `/app` is writable only for that UID. Before asserting an identity,
  identify the pinned image's supported numeric UID and confirm the handoff
  gate and the service still run under it; a candidate render plus a disposable
  restart/write check per image is required. No UID is asserted by assumption.
- **`no-read-only-root-fs` ×2.** The service writes history under the mounted
  PVC trees, but its root filesystem may also need scratch space (compiler/
  toolchain caches, temp analysis artifacts). Establish every path the process
  writes, mount explicit writable volumes for the non-PVC ones, then seal the
  root and prove the handoff gate, a real analysis run, and a restart all
  succeed. The handoff markers must stay on the PVCs, never on ephemeral
  storage.
- **`unset-cpu-requirements`.** The deployed values request `cpu: 100m` with no
  CPU limit. Whether to add one changes throttle behavior on the analysis
  hot path: a low cap turns CPU-bound formatting into wall-clock stalls, a high
  cap is theatre. Obtain measured CPU floors/ceilings from a representative
  run on the pinned image before setting anything; do not copy another
  workload's number.
- **`no-liveness-probe` and `no-readiness-probe`.** The container declares a
  service port but the chart defines no probes. Before adding them, establish
  what a real health signal is for this workload: the readiness signal must
  distinguish "serving" from "wedged behind a long analysis", and liveness must
  never restart a pod that is correctly busy. A TCP probe on the service port
  would restart busy-but-healthy pods; an HTTP endpoint must be confirmed to
  exist in the image first.
- **`non-isolated-pod`.** The release ships no NetworkPolicy. Do not add a
  default-deny or guessed-peer policy. A reviewed policy needs the actual
  ingress caller (whoever posts work to the service port), any egress the
  analysis performs (source fetches, package indexes, Harbor/pull-time-only if
  pulls are node-side), and DNS, plus positive/negative tests in a disposable
  environment.

## Required approval to close

Every item above is a residual technical decision, not an exception or a strict
green claim. Closing any one needs an offline positive/negative render test plus
a disposable runtime check scoped to that change (image UID and writable
surface, measured CPU bounds, probe semantics under load, or network
allow/deny). The `require-existing-format-data` gate must pass in every such
check. No production rollout or cluster operation is part of this review.
