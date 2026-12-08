# Deeperseeker manifest findings: residual decisions

This is a source/render review. No credential transport, volume, node placement or
network behavior was changed to produce it, and no finding is suppressed or waived.

The app container used to be the only container in the pod without a security
context: both `prepare-service-vpn` and `service-vpn` ran as uid 1000 with a
read-only root and dropped capabilities, and the pod already declared
`fsGroup: 10001`, while the process that serves the UI and talks to the upstream
ran unrestricted.

## Closed

`run-as-non-root` and `no-read-only-root-fs` for the `deeperseeker` app container.
The chart now asserts `runAsNonRoot` with numeric `runAsUser`/`runAsGroup` 10001,
`allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true` and
`capabilities: drop: [ALL]`, matching the hardening its own sidecars already had.

The identity is not invented. The pinned image declares it (`USER appuser`,
`appuser:x:10001:10001`), so this restates the contract the digest already has,
which is the authoritative image evidence the earlier notes asked for. The numeric
UID matters beyond `runAsNonRoot: true`: with only the boolean, a later image
re-pinning could move the process back to a root user and kubelet would still
accept the pod.

Read-only root is bounded by where the app actually writes, verified inside the
pinned digest as uid 10001: `/app/data` and `/dev/shm` are writable, and `/tmp`
is writable only because the chart mounts it, not because of anything the image
or the container engine guarantees. `/app` (also `HOME`) is deliberately not
writable. `/dev/shm` was checked both with and without the chart's memory-backed
`emptyDir`, because `fsGroup` does not apply to it and Chromium needs it either
way.

An earlier revision of this note claimed `/tmp` needed no mount because the
pinned image ships it as a world-writable directory (mode 1777). That was wrong,
and the empirical check that seemed to confirm it was invalid: the local test
engine (a crun/podman backend) mounts a writable tmpfs over `/tmp` by default,
while Kubernetes' own CRI (containerd, CRI-O) does not. `readOnlyRootFilesystem:
true` makes the whole root filesystem read-only at the mount layer, so a
directory's own POSIX mode stops mattering entirely -- confirmed directly with
`docker run --read-only --tmpfs /tmp:ro ... touch /tmp/w`, which fails with
"Read-only file system" even against the image's own 0777 `/tmp`. The chart now
mounts `/tmp` as its own memory-backed `emptyDir` instead of inheriting an
engine default the deployment never controlled.

`tests/fast/test_deeperseeker_container_identity.py` pins the numeric UID against
the pod `fsGroup` and the `/app/data` volume, and requires both writable paths to
stay mounted, so a mount rename or an identity change fails offline.

## Residual decisions — not closed by this change

- **Secret transport.** `DEEPSEEKER_ADMIN_USER`, `DEEPSEEKER_ADMIN_PASSWORD` and
  `DEEPSEEKER_API_KEY` arrive as environment variables from the named Secret. Only
  move these to file delivery after the application is shown to read them from disk
  and after secret rotation and restart behavior are proven.
- **Resource requests.** The unset CPU/memory findings stay: obtain measured floors
  from representative browser-backed requests instead of copying the sidecar values.
- **Network isolation.** The NetworkPolicy peer set and its host-network
  enforcement still need positive/negative tests in a disposable environment.

Required acceptance for the residual items is an offline positive/negative render
test plus a disposable runtime test covering login, a real browser-backed request,
session persistence across restart and rollback. No production rollout or cluster
operation is claimed here.

## Blocked by a pinned admission digest

The identical change was built and verified for the `socrat-bot` bot container,
whose image also declares a numeric identity (`USER 65532`, matching that pod's
`fsGroup: 65532`), and the same writable-path proof held: both chart mounts are
`readOnly: true` and the app reaches its database-startup step under a read-only
root with `/tmp` as its only write target. It was reverted.

`bot_routes()` in `services/public_entry/native_bundle.py` pins the SHA256 of the
rendered socrat-bot documents, so any edit to `charts/socrat-bot` -- including
adding a securityContext -- makes that digest diverge and raises `unreviewed
native HTTP owner`, which fails `test_native_web_bundle.py` and the public
entrance parity gate. Clearing it means editing a pinned value inside a security
boundary, which is its own reviewed change and out of scope for a manifest fix.

The same pinning already blocks `charts/format-quorum`
(`ci/quality/closed_root_owners.py`). Two manifest defects are therefore gated on
owner-reviewed pin updates rather than on missing evidence; the socrat-bot
residual note above is left unchanged because that finding remains open.
