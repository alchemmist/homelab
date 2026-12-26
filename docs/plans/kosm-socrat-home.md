# Hand Socrat's application management to Kosm

The [root Kosm stack](../../kosm.toml) manages the production Argo CD,
Authentik and `socrat-home` releases. The Argo CD `apps` glob selects the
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
   `kosm-platform` ServiceAccount and the scheduler suspended. Because this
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
   three Applications have no sync in progress. Retire the root **first**,
   so it cannot re-create the three Applications or prune their resources.
   Use non-cascading deletion from the authorized Argo operator context.

   ```sh
   argocd app delete root --cascade=false --yes
   argocd app delete argo-cd --cascade=false --yes
   argocd app delete socrat-home --cascade=false --yes
   argocd app delete authentik --cascade=false --yes
   ```

   Verify those four Application objects are absent and that the other
   Applications, Argo controller and public routes are still present. The
   retired root manifest remains available for rollback. Merging with the
   old root still active can cascade-delete the live Argo CD release, since
   the source deletes its old self-management Application and the old Authentik Application.

4. Set `KOSM_STACK_REPOSITORY` to
   `https://github.com/alchemmist/homelab.git` and `KOSM_STACK_BRANCH` to
   `main`. Leave `KOSM_STACK_NAMESPACE` and `KOSM_STACK_IMAGE_PREFIX` empty.
   Enable scheduled sync once the old owners are stopped and the merge is
   ready. The job syncs the merged stack when it appears on main.

## Verify the handoff

Check the scheduled job log for the merged Git SHA. Confirm the Argo server
and controller rollouts, Argo sign-in, and reconciliation of an existing
Application from the new catalog. Verify the production homepage and static
assets over HTTPS. Check existing certificate and ingress state before
considering the cutover complete.

If the handoff needs to be reverted, suspend Kosm sync and wait for its
active job to exit. Revert the handoff through Git, then restore the old
root Application from the reverted revision. Let it re-create the original
three Application declarations and verify both public routes.
