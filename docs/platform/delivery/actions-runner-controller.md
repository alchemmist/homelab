# GitHub Actions Runner Controller on Socrat

Only the controller is deployed. No runner scale sets are registered, so workflows cannot target `runs-on: socrat` yet. Keep existing runner labels until a repository passes an end-to-end check.

## Deployment and verification

The [Argo CD application](../../../deploy/argocd/apps/arc-controller.yaml) pins the official `gha-runner-scale-set-controller` chart to `0.15.1`. The controller runs in `arc-systems` and watches only [arc-runners](../../../deploy/platform/arc/namespace.yaml). The runner namespace enforces the baseline Pod Security Standard. The four ARC CRDs are cluster-wide.

Commit changes to `main`. The root application reconciles the child definition automatically; sync only `arc-controller` for controller changes. The child uses server-side apply and has no automated sync policy.

```sh
kubectl --context Socrat -n argocd get applications.argoproj.io arc-controller
kubectl --context Socrat -n arc-systems rollout status deployment/arc-controller-gha-rs-controller --timeout=90s
kubectl --context Socrat get crd -o name | grep 'actions.github.com$'
kubectl --context Socrat -n arc-runners get autoscalingrunnersets.actions.github.com
```

Expect `Synced` and `Healthy`, a successful rollout and four CRDs. An empty scale set list is expected for the controller-only installation. After onboarding, check the scale set objects rather than counting idle pods: a set can scale to zero.

## Planned repository onboarding

1. Select trusted repositories. `alchemmist` is a personal account, so configure one repository-scoped `gha-runner-scale-set` release per repository, not an account-wide pool. Do not run untrusted pull request code on Socrat. Review isolation before sharing a namespace across repositories.
2. Install a GitHub App only on the selected repositories with repository Administration read/write and Metadata read access. Provision `github_app_id`, `github_app_installation_id` and `github_app_private_key` in a Kubernetes Secret in `arc-runners` outside Git. Reference its name via `githubConfigSecret`.
3. Set `githubConfigUrl` to the repository URL and choose a unique scale set name for `runs-on`. Start at zero idle runners. Review aggregate capacity before adopting the proposed maximum of five runners per repository at 2 CPU and 4 GiB each.
4. For image builds, evaluate an isolated BuildKit builder. Do not mount the node Docker socket or enable privileged Docker-in-Docker under the baseline policy. No builder is deployed yet.
5. Before migrating workflows, verify registration and run an explicitly approved, trusted smoke job. Check that the ephemeral runner exits and a test image builds without publishing it. Controller health alone does not verify GitHub authentication or image builds.

## Monori pilot (inactive)

[The application](../../../deploy/argocd/apps/arc-monori.yaml) requires manual sync.
It allows one ephemeral job at a time, not one reserved worker. Use the existing Monori repository.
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
variable does not deregister the pool. Keep production jobs hosted until isolated builds, required tools,
registry connectivity and cluster capacity are verified.
