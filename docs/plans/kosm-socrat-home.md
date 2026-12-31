# Hand Socrat's application management to Kosm

The [root Kosm stack](../../kosm.toml) manages the production Argo CD,
Authentik, Harbor, Rancher and `socrat-home` releases. The bootstrap separately configures the
Kosm runtime overlay through `KOSM_STACK_RUNTIME_PATH`. The platform Job
applies it independently of Argo CD. The Argo CD `apps` glob selects the
delegated Application manifests. Argo CD executes those Applications.
The host Ansible and DNS workflows continue operating their existing targets.

Kosm renders Authentik from the official Helm release at its declared
version. It connects the existing PostgreSQL database using the current
runtime, password and CA Secrets. Website middleware and Authentik
blueprints are source assets. The old local Authentik chart and Helm values
provide an offline render reference for existing quality checks.

The stack selects the Argo CD and Authentik chart versions. The lock carries
their reviewed archive SHA-256 digests, which Kosm verifies before rendering.
The Rancher observer proxy keeps its reviewed image digest. The Rancher helper
image is used by chart hooks that the native renderer skips.
Kosm skips Argo CD initialization hooks when the Redis Secret exists.
It derives the Argo OIDC issuer from the Authentik URL, preserves the
existing client ID and Secret and reconciles the corresponding Authentik
application. The bootstrap identity needs access to execute in the
Authentik server pod.


## Review the generated platform lock

Run `kosm render --runtime-overlay deploy/kosm-active` after changing
the platform declarations or its chart and manifest inputs. Run
`kosm render --check` to compare a fresh render with the checked-in
lock. Review both files in the same PR. The named `home` image pins the
homepage deployment in the lock. Use `kosm update home` to refresh its
selected registry tag and review the new digest. The cutover Job requires the
lock, and scheduled reconciliation consumes its rendered objects.

The lock records each delegated Argo Application and its digest.
Argo CD continues to reconcile the child resources from the sources
in those Applications. For disaster recovery, restore the referenced
credentials and persistent data from the relevant service backups
before deploying the lock with operator Kubernetes credentials.

## Rehearse recovery on an empty cluster

Pin the reviewed Socrat commit, its `kosm.lock`, and the compatible Kosm CLI
or platform image before starting. The recovery operator uses an independent
Kubernetes admin credential. The locked plan only covers the Socrat resources
listed in it.

For an API admission rehearsal, create a disposable k3d cluster named
`socrat-recovery-<unique-name>` with a loopback API endpoint, Traefik disabled,
and both default kubeconfig update and context switching disabled. Export that
cluster's kubeconfig to a private file. Render the reviewed cert-manager CRDs
from `charts/cert-manager` with `crds.enabled=true`, use the CRDs from the
reviewed Prometheus Operator chart, and provide the Traefik CRDs that match the
cluster distribution. Supply the management CRDs from the reviewed Rancher
installation if available.

```sh
PYTHONPATH="$PWD" uv run --locked python scripts/rehearse-kosm-recovery.py \
  --kubeconfig "$REHEARSAL_CONFIG" \
  --crds "$CERT_MANAGER_CRDS" --crds "$PROMETHEUS_CRDS" \
  --crds "$TRAEFIK_CRDS" --crds "$RANCHER_CRDS"
```

Omit a `--crds` input when it is unavailable. The rehearsal installs only
namespaces, CRDs, and empty Secret references in the disposable cluster.
It sends the locked objects through server-side dry run and reports failed
API group/kind batches and the admitted object count. Record the Kubernetes
version, reviewed Git revision, source of each CRD set, and result. Delete the
dedicated cluster after collecting the result. Pod readiness, controller
reconciliation, and data restoration are separate recovery acceptance checks.

A local rehearsal on k3s v1.36.0 admitted 243 of 246 locked objects against
the clean API server. The remaining three were `GlobalRole`, `RoleTemplate`,
and `ClusterRoleTemplateBinding` in `management.cattle.io/v3`. Their Rancher
CRDs were absent. The rehearsal used synthetic Secret references and did not
start application workloads or restore data.

For a functional restore, isolate the replacement cluster from production
DNS, external webhooks, and public ingress until an operator authorizes
traffic. Restore the required CRDs and cluster prerequisites before applying
the plan. Recreate namespaces, storage classes, node placement prerequisites,
registry pull credentials, database CA and runtime Secrets, and TLS and OIDC
credentials from the protected recovery inventory. Restore and validate the
PostgreSQL and Harbor data on isolated storage using the service backup
runbooks. Ensure the reviewed container digests and delegated Argo sources
remain reachable from the replacement environment.

Use the replacement cluster's explicit kubeconfig with
`kosm diff --locked --platform` to validate the plan and
`kosm deploy --locked --platform` to apply it. Verify Argo CD CRD discovery and
catalog reconciliation, Authentik's database connection and OIDC login,
Harbor repository reads, and the published service routes against the restored
environment. Record which backup sets were restored and compare the results
against their recovery checks before authorizing any traffic.

## Run the one-time cutover

Merge [Kosm PR #106](https://github.com/markmelix/kosm/pull/106) and wait for
its platform image to publish. Bring
[Socrat PR #1080](https://github.com/alchemmist/homelab/pull/1080) to a
mergeable state and keep it open. Run the following from the Socrat PR
checkout using Bash, an authenticated GitHub CLI, kubectl, jq, curl, Helm, yq v4 (Mike Farah), sha256sum and
Docker Buildx. Use the production context from an operator machine with
cluster administrator access and access to the Rancher HTTPS endpoint.

```sh
./scripts/cutover-kosm.sh <production-kube-context>
```

The script pins the platform image by digest, installs its suspended
scheduler with a dedicated cluster-admin ServiceAccount and runs a
server-side dry run of the reviewed PR head. The private
`reviewed-inputs.json` records its Git revision and tree fingerprint,
along with the path and tree fingerprint of `deploy/kosm-active`. The
whole-tree check also covers any overlay inputs referenced elsewhere in
the repository. Review the saved inputs and log before
confirming the context. In particular, check the Argo controller, server,
Application catalog and public Ingress against live state. The check log
includes an inventory and a redacted diff of critical fields from the API.
It skips credential values. The one-time adoption Job must reproduce
the approved desired-state fingerprint before transferring ownership.
Scheduled synchronization reports conflicts for review.

The script stores the old Applications and a reviewed recovery render of
the legacy Argo CD release under `${XDG_STATE_HOME:-$HOME/.local/state}/socrat-kosm`.
It validates the recovery render against the Kubernetes API and checks the
Applications have no operation in progress. It retires the root first, then the six Applications adopted by
Kosm, using orphan deletion. It checks Rancher's expected cleanup
finalizers before clearing them. When prompted, merge Socrat PR #1080 in
GitHub while the script waits. The old root can prune live resources if
Socrat is merged before the root is retired.

Pause other merges to main from preflight through scheduler activation.
The script requires main to point at the cutover merge and the merged
Git tree to match the reviewed PR tree. It then does a second server-side dry run,
applies the stack, verifies the applied Git revision, waits for key rollouts
and probes the HTTPS routes. It then enables scheduled reconciliation.
Keep the working terminal open until the script exits. If main advances
or the merged tree differs, leave Kosm suspended and follow the rollback
steps below. Bring the revert through review and prepare a fresh cutover.

## Persistent storage during handoff

The platform applies the current stack without pruning objects that leave
its configuration. Disabling or removing Harbor stops reconciliation of
its objects and leaves the registry claim in place. Renaming a component
can create new resources and leaves the old claim in place. Ownership
transfer requires a separate handoff. The migration and rollback verify
that the Bound `harbor/harbor-registry` claim reports the same UID and
volume name. Verify registry data separately from the claim identity.

## Verify the handoff

Sign in to Argo CD through Authentik and check reconciliation of an existing
catalog Application. Verify the homepage static assets, Harbor registry
access, Rancher login and observer resources, and the Kosm builder and MCP
endpoints. HTTPS reachability alone does not verify authenticated flows.

## Roll back the cutover

Interrupt the cutover with Ctrl-C if it is still running. From the same
cutover checkout, run the rollback command with the directory printed
by the original invocation.

```sh
./scripts/cutover-kosm.sh rollback <production-kube-context> <cutover-directory>
```

The script verifies the cluster UID, takes the cutover lock, suspends
Kosm and waits for active platform Jobs. Before Application handoff, this
is sufficient to stop reconciliation. After handoff, it restores the
saved six Applications and then the root. If the first Kosm sync started,
it first reapplies the saved Argo CD configuration and waits for its
controller and server.

If Socrat PR #1080 was merged, the script pauses at the Git boundary.
Use GitHub to revert the cutover and land the revert through the normal
review flow, then run the same rollback command again. The script checks
that the legacy catalog is back on main before restoring Argo ownership.
It reports when those Applications are synced. Check their health and
authenticated routes afterward.

Keep the private cutover directory until the rollout is accepted. If
the operator process was killed without cleaning up, verify that it is
no longer running before clearing the `socrat-cutover-lock` ConfigMap in
`kosm-platform` and retrying. The script preserves existing Secrets, PVCs
and CRDs. Data recovery and reversal of changes within databases require
the service recovery procedures and backups.
