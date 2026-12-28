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

Kosm selects the latest stable Argo CD chart from the upstream Helm
repository and skips initialization hooks when the Redis Secret exists.
It derives the Argo OIDC issuer from the Authentik URL, preserves the
existing client ID and Secret and reconciles the corresponding Authentik
application. The bootstrap identity needs access to execute in the
Authentik server pod.


## Run the one-time cutover

Merge [Kosm PR #100](https://github.com/markmelix/kosm/pull/100) and wait for
its platform image to publish. Bring
[Socrat PR #1080](https://github.com/alchemmist/homelab/pull/1080) to a
mergeable state and keep it open. Run the following from the Socrat PR
checkout using Bash, an authenticated GitHub CLI, kubectl, jq, curl and
Docker Buildx. Use the production context from an operator machine with
cluster administrator access and access to the Rancher HTTPS endpoint.

```sh
./scripts/cutover-kosm.sh <production-kube-context>
```

The script pins the platform image by digest, installs its suspended
scheduler with a dedicated cluster-admin ServiceAccount and runs a
server-side dry run of the reviewed PR head. Review the saved log before
confirming the context. In particular, check the Argo controller, server,
Application catalog and public Ingress against live state. The Argo CD
chart can change independently of Git.

The script saves the old Applications and checks they have no operation in
progress. It retires the root first, then the six Applications adopted by
Kosm, using orphan deletion. It checks Rancher's expected cleanup
finalizers before clearing them. When prompted, merge Socrat PR #1080 in
GitHub while the script waits. The old root can prune live resources if
Socrat is merged before the root is retired.

The script verifies the merge is on main, does a second server-side dry run,
applies the stack, verifies the applied Git revision, waits for key rollouts
and probes the HTTPS routes. It then enables scheduled reconciliation.
Keep the working terminal open until the script exits.

## Verify the handoff

Sign in to Argo CD through Authentik and check reconciliation of an existing
catalog Application. Verify the homepage static assets, Harbor registry
access, Rancher login and observer resources, and the Kosm builder and MCP
endpoints. HTTPS reachability alone does not verify authenticated flows.

If the script stops, inspect its private cutover directory and the named
Kubernetes Job before retrying. The script requires the old root to be
present at startup. After the root is retired, finish or roll back the
handoff from the observed cluster state. Keep scheduled sync suspended
until the first reconciliation is verified. For a rollback after the merge,
suspend Kosm sync and wait for any active Job, revert the handoff through
Git, then restore the old root Application from the reverted revision.
Restore root from the saved declaration if Socrat was never merged.
Allow root to re-create the original six Application declarations and
verify the public routes.
