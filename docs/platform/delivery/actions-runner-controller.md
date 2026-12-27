# GitHub Actions Runner Controller on Socrat

The controller manages the repository-scoped `monori-main` scale set. No shared `socrat` runner exists.

## Deployment and verification

The [Argo CD application](../../../deploy/argocd/apps/arc-controller.yaml) pins the official `gha-runner-scale-set-controller` chart to `0.15.1`. The controller runs in `arc-systems` and watches only [arc-runners](../../../deploy/platform/arc/namespace.yaml). The runner namespace enforces the baseline Pod Security Standard. The four ARC CRDs are cluster-wide.

Commit changes to `main`. The root application reconciles the child definition automatically; sync only `arc-controller` for controller changes. The child uses server-side apply and has no automated sync policy.

```sh
kubectl --context Socrat -n argocd get applications.argoproj.io arc-controller
kubectl --context Socrat -n arc-systems rollout status deployment/arc-controller-gha-rs-controller --timeout=90s
kubectl --context Socrat get crd -o name | grep 'actions.github.com$'
kubectl --context Socrat -n arc-runners get autoscalingrunnersets.actions.github.com
```

Expect `Synced` and `Healthy`, a successful rollout and four CRDs. Expect `monori-main` in the scale set list. It can scale to zero idle pods.

## Planned repository onboarding

1. Select trusted repositories. `alchemmist` is a personal account, so configure one repository-scoped `gha-runner-scale-set` release per repository, not an account-wide pool. Do not run untrusted pull request code on Socrat. Review isolation before sharing a namespace across repositories.
2. Install a GitHub App only on the selected repositories with repository Administration read/write and Metadata read access. Provision `github_app_id`, `github_app_installation_id` and `github_app_private_key` in a Kubernetes Secret in `arc-runners` outside Git. Reference its name via `githubConfigSecret`.
3. Set `githubConfigUrl` to the repository URL and choose a unique scale set name for `runs-on`. Start at zero idle runners. Review aggregate capacity before adopting the proposed maximum of five runners per repository at 2 CPU and 4 GiB each.
4. For image builds, evaluate an isolated BuildKit builder. Do not mount the node Docker socket or enable privileged Docker-in-Docker under the baseline policy. No builder is deployed yet.
5. Before migrating workflows, verify registration and run an explicitly approved, trusted smoke job. Check that the ephemeral runner exits and a test image builds without publishing it. Controller health alone does not verify GitHub authentication or image builds.

## Monori runner pool

[The application](../../../deploy/argocd/apps/arc-monori.yaml) requires manual sync.
It allows up to fourteen concurrent ephemeral jobs on socrat-0 and socrat-5, with no idle minimum.
A soft hostname spread counts only `socrat.io/runner: monori-main` pods across
eligible nodes. It favors a difference of at most one without making a busy
or unavailable node block new jobs. This is not a quota or a strict 7/7 split.
It does not move running pods. Compare placement during small bursts as well as
checkout and result collection durations by node. Roll back the spread if the
slower node increases release latency more than the load reduction warrants.
Each runner requests 350m CPU, 1792 MiB RAM and 2 GiB ephemeral storage. Fourteen
request 4.9 CPUs, 24.5 GiB RAM and 28 GiB storage; combined limits are 28 CPUs,
56 GiB RAM and 112 GiB storage. Requests do not guarantee simultaneous peak use.

Sync the `socrat-monori-ci` PriorityClass via `arc-controller` before switching
the runner template. It is not the cluster default. CI cannot preempt other
pods, but ordinary workloads may preempt CI. Verify placement and check both
nodes for memory pressure, eviction, OOM kills and sustained pending runners.
Compare full runs with similar job sets and cache state. Track time to release,
queue wait, checkout and dependency resolution, including failures. Do not count
a mixed rollout as a baseline. If contention increases, restore ten runners at
500m CPU and 2304 MiB each and sync only `arc-monori`. Keep the priority class
until no templates or pods reference it.

Require approval for all external contributors and review workflow and executable changes before approval.
Neither this policy nor the `socrat-main` environment prevents other jobs from requesting the runner.
Treat any runner as potentially executing untrusted code.

Before registering, sync the controller application's [policy](../../../deploy/platform/arc/monori-network-policy.yaml)
and verify enforcement with a disposable pod labeled `socrat.io/runner: monori-main`. Test DNS and GitHub
HTTPS, blocked private endpoints and the Kubernetes API. Check node-local access separately: Kubernetes
NetworkPolicy does not guarantee isolation from the local node. Do not register until these checks pass.

Verify `monori-arc-github-app` exists as described above, then manually sync
only `arc-monori`. Set the Monori repository variable `SOCRAT_RUNNER_SMOKE` to `enabled`, dispatch
`Socrat runner smoke` on `main`, then remove the variable. Confirm the pod disappears. Disabling the
variable does not deregister the pool. The runner does not have a Docker daemon. Keep Compose and Buildx jobs on isolated external runners.


### Refresh the Monori image

Build [the runner Dockerfile](../../../services/monori-runner/Dockerfile) with a Linux amd64 builder.
Use only `services/monori-runner` as the build context. Push a unique `ci-runner-<image-id>` tag to
`ghcr.io/alchemmist/monori`, never a release tag. The public image must contain no credentials.
Test the resulting manifest digest in a disposable non-root Job under the runner policy on both nodes:
compile a Rust program, check the installed wasm target, and run a query against a local PostgreSQL
cluster on a Unix socket. Also run `python3 -m venv /tmp/check` followed by
`/tmp/check/bin/python -m pip check`. A successful `uv venv` alone does not test
`ensurepip`, which pip-audit needs. Verify `gitleaks version` and `lychee --version`
against the project installer; update their Linux amd64 checksums with the versions.
Pin that digest in `arc-monori` and manually sync just this application.
The existing listener secret must never be mounted in the runner container.

### Runner DNS trial

The runner egress policy permits external HTTPS only over IPv4. Use `no-aaaa`
for glibc lookups in this pod template only. Remove it before enabling IPv6
or requiring DNSSEC validation in the stub resolver. Clients with their own
resolvers can still request AAAA records.

A disposable pod on each node used the runner image and network policy without
runner credentials. Six passes rotated `RES_OPTIONS` for fresh Python processes
calling `socket.getaddrinfo` on github.com, api.github.com, pypi.org,
files.pythonhosted.org, registry.npmjs.org and static.crates.io. Each cell shows
median / nearest-rank p95 milliseconds across 36 calls, not job durations.

| Node | ndots:1 | single-request-reopen | no-aaaa |
| --- | ---: | ---: | ---: |
| socrat-0 | 11.5 / 102 | 12.5 / 74 | 9 / 60 |
| socrat-5 | 40 / 153 | 57.5 / 320 | 35 / 156 |

After a targeted sync, verify the option on new pods. Compare checkout and
`uv lock` durations on comparable successful push jobs by node and cache state.
Remove the option if resolution fails or job latency regresses. The small DNS
sample does not establish a workflow speedup.

### Node.js tool cache

`seed-tools` copies Node.js 22.24.0 from the pinned amd64 `node:22.24.0-bookworm-slim`
image into the pod's own `emptyDir`. Only the npm package directory comes from
`node:24.13.0-bookworm-slim`, mounted read-only by amd64 digest, to provide
npm and npx 11.6.2 without a global install. The Node 24 executable is not
copied. The runner reads `RUNNER_TOOL_CACHE=/tools`.
`actions/setup-node` can use `node/22.24.0/x64` and its sibling `x64.complete`
for matching requests. Other versions can still download normally. The directory
is not added to PATH before setup. No writable cache survives the job.

Refresh the image digest, directory version and version assertion together for
Node security patches. Refresh the npm source digest and version assertion
when the project changes its npm pin. Before syncing `arc-monori`, run the template on both
nodes in disposable pods without runner credentials. Replace the runner command
with checks for the completion marker, `node -v`, `npm -v` and `npx -v` with the
cached `bin` first on PATH. This also warms the image on each node. A missing
image or failed init blocks all new jobs, not just JavaScript jobs. Check init
duration and `Found in cache` in subsequent setup-node logs. Revert the cache
change and sync only `arc-monori` if initialization fails or costs outweigh hits.

### uv tool cache

The same init container mounts the pinned amd64 Astral images for uv 0.13.13
and 0.14.0 as read-only Kubernetes image volumes. It copies the static musl
`uv` and `uvx` binaries into `/tools/uv/<version>/x86_64`, checks the version
and writes the sibling `x86_64.complete` marker expected by `setup-uv`.
This caches executables only, not package metadata, wheels or lock results.

When refreshing a version, update its image digest, mount and init loop together.
Test both nodes as above, also checking `uvx --version` and creating an offline
virtual environment with each cached `uv` using `/usr/bin/python3`. Confirm
`Found uv in tool-cache` in actual setup logs. Check for image volume support
before adding nodes. Missing images block pod startup; revert this change and
sync only `arc-monori` to retain the Node cache without the uv volumes.

### Cache download budget

Trial `SEGMENT_DOWNLOAD_TIMEOUT_MINS=3` for compatible Actions clients. This is
elapsed time per segment, not an idle timeout or a deadline for the whole step.
One minute cut off at least five restores in run `51976782945`. With the default
ten minutes in `51985839703`, Prettier reported a failed restore after 101 seconds
but setup-node did not exit until 603 seconds. Its pinned cache helper clears the
timer on fulfillment, not rejection. Three minutes leaves room for observed
90–105 second setups while limiting this timer on failed downloads.

Compare restore warnings, setup plus install and lock times, and release duration
on subsequent full runs. Remove the override if cold installs outweigh savings.

### Shell formatter

The `shfmt` image volume pins the Linux amd64 manifest of `mvdan/shfmt:v3.10.0`.
The init container copies and verifies the binary before the runner mounts it at
`/usr/local/bin/shfmt`. This avoids a release download in every job that calls
`install-tools.sh`, including Gitleaks. The installer skips commands on PATH,
so keep the digest and version check aligned with the project's pin. Prewarm
both nodes using disposable pods and check `shfmt --version` and `shfmt -d`
on formatted input before syncing. Do not mount over the entire bin directory.

### Lint tools

The same init step installs Actionlint 1.7.7, ShellCheck 0.12.0 and Hadolint
2.12.0 from pinned Linux amd64 images. Use the ShellCheck image, not the older
ShellCheck bundled with Actionlint. Verify each executable in the runner, not
just the source image, before changing a digest. The installer skips commands
already on PATH. Do not remove the fallback installer for other tools.

Test the full template without credentials on both nodes and require successful
init and runner exit codes. Check `actionlint -version`, `shellcheck --version`
and `hadolint --version`, then pipe `echo hello` to `shellcheck -s bash -` and
`FROM alpine:3.22` to `hadolint -`. Compare cold pull and warm startup times:
missing image volumes can delay every job, even those not using the linters.

### Stalled Git transfers

The runner supplies URL-specific Git configuration for the Monori HTTPS remote
used by checkout. Git stops a transfer below 512 bytes/s for 60 seconds, not a
healthy transfer that takes more than a minute. This allows the pinned checkout
action to retry a stalled fetch (up to three attempts total). The Git settings
also apply to other Git operations against that URL, which may not retry.
They do not control cache or artifact uploads. The runner reserves the first
two `GIT_CONFIG_*` entries; check for conflicts before adding more settings.

In a credential-free test pod, check `git config --get-urlmatch http.lowSpeedTime
https://github.com/alchemmist/monori` and the corresponding `http.lowSpeedLimit`.
Expect 60 and 512 respectively, and no override for an unrelated repository.
Monitor checkout retries and failures as well as duration. Remove the two entries
and count together if retries amplify congestion or interrupt slow valid transfers.

### Local dependency seeds on socrat-5

`arc-controller` manages a private static service, a local-path volume and the
`monori-cache-hook` ConfigMap. Sync those resources before the `arc-monori`
runner template. The Service accepts only node-local traffic and the server has
no egress. The runner policy allows TCP 8080 to that pod only. Runner pods never
mount the archive volume. Only an operator-created builder writes to it. Do not
let builds upload their own caches, pass credentials to the builder, or expose
this service through ingress. The ConfigMap is executable code: protect write
access like the runner template itself.

The job-start hook selects at most one archive for matching Monori job IDs on
socrat-5. It checks SHA-256 against a Git pin before extraction. No service
response is trusted as a checksum. The archives contain public dependency data,
not private project files. A missing, slow or mismatched archive leaves ordinary
package resolution in place. A missing hook ConfigMap can prevent pod startup.
The workflow's own GitHub restore and save steps still run. Watch `Socrat:` lines
in runner job logs and compare complete job timings, not just extraction time.

- npm: locked `tools/lint` dependencies only, not the unlocked web application.
- uv: selected Python 3.12 wheels, not a complete environment or a PyPI mirror.
- Cargo: sparse index and crate archives for `Cargo.lock`, no build output.

To refresh, review the public Monori revision and manifest digests in
`services/monori-runner/cache/build.sh`. Only use public registry dependencies.
After review and commit, run each builder separately, replacing `npm` with `uv`
or `cargo` as needed. Run from the repository root with PyYAML installed.

```sh
job=$(python3 services/monori-runner/cache/job.py npm | kubectl --context Socrat create -f - -o name)
kubectl --context Socrat -n arc-runners wait --for=condition=complete "$job" --timeout=730s
kubectl --context Socrat -n arc-runners logs "$job" -c runner --tail=1
```

The builder verifies manifests, uses disabled npm scripts, wheel hashes or a
locked Cargo fetch, and tests offline reuse. Check a fresh credential-free pod
on socrat-5 with the candidate digest before updating `monori-cache-hook` via
Git. Check `npm ci --offline --ignore-scripts`, `uv pip install --offline`
with the builder requirements, or `cargo fetch --frozen`. Check that socrat-0
skips the hook. Archive digests may change on rebuild. Keep previous pins for
rollback; monitor local disk and retire unused files separately. The 2 GiB PVC
request is not an enforced filesystem quota. To disable, revert the runner
hook and mount first. Never remove the claim while consumers are active.
