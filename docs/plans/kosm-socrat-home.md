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


## Prepare the merge

1. Merge [the Kosm bootstrap](https://github.com/markmelix/kosm/pull/100)
   first. Pin its published platform image and install it with the distinct
   `kosm-platform` ServiceAccount and the scheduler suspended. Set
   `KOSM_STACK_RUNTIME_PATH` to `deploy/kosm-active` before the dry run. Because this
   stack applies Argo's cluster-scoped RBAC and CRDs, the bootstrap operator
   grants that identity cluster-level installation rights. Use only a
   reviewed Socrat branch as the source for this identity.
2. Run a server-side dry run from the PR branch using the same Pod template
   and identity. Check the logged commit and compare the Argo controller,
   server, Application catalog and public Ingress against live state.
   Resolve unexpected differences before the handoff. A newly published
   upstream chart can change the render without a Socrat commit.

   ```sh
   kubectl -n kosm-platform create job kosm-cutover-check \
     --from=cronjob/kosm-platform --dry-run=client -o json |
     jq '.spec.template.spec.containers[0] |= (
       .args = ["check"] |
       .env += [
         {"name":"KOSM_STACK_REPOSITORY","value":"https://github.com/markmelix/socrat.git"},
         {"name":"KOSM_STACK_BRANCH","value":"declare-kosm-pilot"}
       ]
     )' |
     kubectl create -f -
   kubectl -n kosm-platform wait --for=condition=complete job/kosm-cutover-check --timeout=300s
   kubectl -n kosm-platform logs job/kosm-cutover-check
   ```

3. With the new scheduler still suspended, confirm the old root and the
   six Applications have no sync in progress. Retire the root **first**,
   so it cannot re-create the six Applications or prune their resources.
   Use non-cascading deletion from the authorized Argo operator context.

   ```sh
   argocd app delete root --cascade=false --yes
   argocd app delete argo-cd --cascade=false --yes
   argocd app delete socrat-home --cascade=false --yes
   argocd app delete authentik --cascade=false --yes
   argocd app delete harbor --cascade=false --yes
   argocd app delete kosm --cascade=false --yes
   ```

   Retire Rancher separately. Its stored post-delete finalizers can run
   cleanup hooks even when cascading deletion is disabled. Stop its
   reconciliation and verify the live finalizers match the old declaration.
   The JSON Patch tests the exact list before clearing it. If the test fails,
   inspect the live owner before continuing.

   ```sh
   kubectl -n argocd annotate application rancher argocd.argoproj.io/skip-reconcile=true --overwrite
   kubectl -n argocd patch application rancher --type=json -p '[
     {"op":"test","path":"/metadata/finalizers","value":[
       "resources-finalizer.argocd.argoproj.io",
       "post-delete-finalizer.argocd.argoproj.io",
       "post-delete-finalizer.argocd.argoproj.io/cleanup"
     ]},
     {"op":"replace","path":"/metadata/finalizers","value":[]}
   ]'
   argocd app delete rancher --cascade=false --yes
   ```

   Verify those seven Application objects are absent and that the other
   Applications, Argo controller and public routes are still present. The
   retired root manifest remains available for rollback. Merging with the
   old root still active can cascade-delete the live Argo CD release, since
   the source deletes its old self-management Application and the old Authentik Application.

4. Set `KOSM_STACK_REPOSITORY` to
   `https://github.com/alchemmist/homelab.git` and `KOSM_STACK_BRANCH` to
   `main`. Set `KOSM_STACK_RUNTIME_PATH` to `deploy/kosm-active` in the
   bootstrap ConfigMap. Leave `KOSM_STACK_NAMESPACE` and
   `KOSM_STACK_IMAGE_PREFIX` empty.
   Enable scheduled sync once the old owners are stopped and the merge is
   ready. The job syncs the merged stack when it appears on main.

## Verify the handoff

Check the scheduled job log for the merged Git SHA. Confirm the Argo server
and controller rollouts, Argo sign-in, and reconciliation of an existing
Application from the new catalog. Verify the production homepage and static
assets over HTTPS. Verify Harbor registry health, Rancher login and
Rancher observer resources, and the Kosm API, builder, and MCP endpoints. Check existing certificate and ingress state before
considering the cutover complete.

If the handoff needs to be reverted, suspend Kosm sync and wait for its
active job to exit. Revert the handoff through Git, then restore the old
root Application from the reverted revision. Let it re-create the original
six Application declarations and verify both public routes.
