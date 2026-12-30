# Rancher server `cluster-admin` residual

> Historical record: the `make manifests` gate was removed in 51a1fb2. Counts, findings and commands below predate that removal and are not runnable today; the remaining offline checks are `python -m ci.quality.charts --schema-inventory` and the focused tests named in each note.


Status: **blocking**, owner-reviewed, intentionally unfixed.

The vendored server chart renders one `ClusterRoleBinding` whose `roleRef` is
`cluster-admin`:

```console
$ helm template rancher charts/rancher \
    --namespace cattle-system --kube-version 1.36.0 \
    --values deploy/platform/rancher/values.yaml \
    --show-only templates/clusterRoleBinding.yaml
```

```yaml
kind: ClusterRoleBinding
metadata:
  name: rancher
subjects:
  - kind: ServiceAccount
    name: rancher
    namespace: cattle-system
roleRef:
  kind: ClusterRole
  name: cluster-admin
  apiGroup: rbac.authorization.k8s.io
```

`ci/quality/rke2-drift/README.md` requires that no `ClusterRoleBinding` in the
rendered output references `cluster-admin`, `admin`, `edit`, or `view` unless
the owner explicitly registered that exception. This document records that
review. It does not waive the finding: the gate still reports
`cluster-admin-role-binding` as blocking, the registry holds no entry for it,
and no rule is disabled.

The same release grants narrower, purpose-built rules to its two hook jobs, and
their bindings reference their own `ClusterRole` (`rancher-post-delete`,
`rancher-pre-upgrade`), not `cluster-admin`. Only the server itself holds the
wildcard.

## Correction to the previous version of this document

The earlier text analysed Rancher **v2.15.2** and cited `HEAD` line numbers for
the mechanism claims. The repo has since vendored **v2.15.3**, so the analysis
has been redone at that commit. The earlier version also cited
`pkg/rbac/escalation.go` and `GetEscalatedRole`; **neither exists in v2.15.3**
(`pkg/rbac/` contains `access_control.go`, `common.go`, `context_access_control.go`,
`inherited.go`, `user_based.go`). It also cited an `UnstructuredObjectFeature`
gate in `pkg/features/feature.go`, which is **not present** in v2.15.3 either.
Those two citations are removed, and the conclusion no longer rests on them.

Losing the escalation-handler claim does not weaken the analysis, because the
*stronger* version of it is directly observable in a file that does exist:
`globalrole_handler.go` copies `globalRole.Rules` into the derived ClusterRole
with no filtering at all, and `globalrolebinding_handler.go` contains no
narrowing logic either. If the source GlobalRole is wildcard, the derived
ClusterRole is wildcard.

Every remaining claim below is a whole-block quotation from upstream
`rancher/rancher` at the tag `v2.15.3`, commit
[`99ab89e90bf1d048f3f7acf7f05b132bf5a23a8e`](https://github.com/rancher/rancher/tree/99ab89e90bf1d048f3f7acf7f05b132bf5a23a8e),
read from `raw.githubusercontent.com` on 2026-01-06. Line numbers are given for
navigation only; the quoted text is the evidence.

## Scope of this analysis

This covers only the controller-runtime cluster that installs Rancher itself:
`deploy/argocd/apps/rancher.yaml` and the vendored `charts/rancher`. Downstream
cluster RBAC, `charts/rancher/ingate`, the `rancher-post-delete` and
`rancher-pre-upgrade` hook `ClusterRole`s, and the per-user GRB/CRB mechanism
are not evaluated here as candidates for narrowing.

## Why the server needs cluster-wide write access

Three behaviours run in this local cluster and each needs cluster-wide write
access. The rendered deployment passes `--add-local=true`, so the local cluster
is installed by this deployment:

```console
$ helm template rancher charts/rancher --namespace cattle-system --kube-version 1.36.0 \
    --values deploy/platform/rancher/values.yaml \
    --show-only templates/deployment.yaml | grep -A8 "args:"
```

### 1. It writes its own CRDs before anything else starts

`pkg/rancher/rancher.go` performs these steps in `start`, so the `rancher`
ServiceAccount needs `customresourcedefinitions` create/update access from the
very first start:

```go
	// Initialize Features as early as possible
	if err := dashboardcrds.CreateFeatureCRD(ctx, restConfig); err != nil {
		return nil, err
	}
```

```go
	// ensure migrated CRDs
	if err := crds.EnsureRequired(ctx, clientSet.ApiextensionsV1().CustomResourceDefinitions()); err != nil {
		return nil, fmt.Errorf("failed to ensure CRDs: %w", err)
	}

	// install all non migrated CRDs
	if err := dashboardcrds.Create(ctx, restConfig); err != nil {
		return nil, fmt.Errorf("failed to create CRDs: %w", err)
	}
```

`pkg/crds/crds.go` confirms these are real writes through the API, and that the
built-in admission path is not an alternative: `EnsureRequired` drives
`crd.BatchCreateCRDs` against the `apiextensions` client.

This is an ordering fact, not just a need: the grants have to exist **before**
Rancher can create anything, which rules out any grant Rancher would have to
self-issue.

### 2. `admin` is seeded as a wildcard GlobalRole and mirrored 1:1 to a ClusterRole

`pkg/data/management/role_data.go` seeds the built-in `admin` GlobalRole:

```go
	rb.addRole("Admin", "admin").
		addRule().apiGroups("*").resources("*").verbs("*").
		addRule().apiGroups().nonResourceURLs("*").verbs("*")
```

`pkg/controllers/management/auth/globalroles/globalrole_handler.go` mirrors the
GlobalRole's rules into a ClusterRole verbatim, with no reduction and no
escalation check:

```go
	desiredClusterRole := &rbacv1.ClusterRole{
		ObjectMeta: metav1.ObjectMeta{
			Name: crName,
			OwnerReferences: []metav1.OwnerReference{...},
			Labels: grLabels,
		},
		Rules: globalRole.Rules,
	}
```

and, for the binding name:

```go
func getCRName(grName string) string {
	return name.SafeConcatName("cattle-globalrole", grName)
}
```

Consequence: a `cattle-globalrole-admin` ClusterRole with `*/*/*` is an
**output** of the running server, produced from server-seeded data. Replacing
the server's `cluster-admin` with that derived ClusterRole is circular (it does
not exist at first install) and would preserve the same wildcard authority in a
differently named object.

### 3. The platform deliberately treats an admin-equivalent grant as wildcard

`pkg/rbac/common.go` defines "is this the admin role" by the wildcard shape
itself, and `pkg/controllers/management/auth/globalroles/globalrolebinding_handler.go`
drives the admin binding names from it:

```go
func IsAdminGlobalRole(gr *v3.GlobalRole) bool {
	if gr == nil {
		return false
	}

	// Global role is the built-in admin role.
	if gr.Builtin && gr.Name == GlobalAdmin {
		return true
	}

	var hasResourceRule, hasNonResourceRule bool
	for _, rule := range gr.Rules {
		if slice.ContainsString(rule.Resources, "*") && slice.ContainsString(rule.APIGroups, "*") && slice.ContainsString(rule.Verbs, "*") {
			hasResourceRule = true
			continue
		}
		if slice.ContainsString(rule.NonResourceURLs, "*") && slice.ContainsString(rule.Verbs, "*") {
			hasNonResourceRule = true
			continue
		}
	}

	// Global role gives full access to all resources and non-resource URLs.
	return hasResourceRule && hasNonResourceRule
}
```

The same file documents the expected rule set as `apiGroups: [*]`,
`resources: [*]`, `verbs: [*]` plus the `nonResourceURLs: [*]` rule. A narrowed
server role would make this local cluster deviate from the platform's own
definition of admin, which is an upstream contract rather than a local choice.

## Why the `rancher` ServiceAccount is not a low-risk identity

- It carries no label or annotation marking it as Rancher's own server
  identity.
- Nothing in this repo or in the vendored chart prevents another workload from
  setting `serviceAccountName: rancher` in `cattle-system`.
- The local kube API server is not exposed publicly, but that is an access
  boundary, not an RBAC boundary: any workload already running in the cluster
  can reach it.

So "another pod could reuse this identity" is a real risk in principle. It is
not currently demonstrable, because there is no concrete untrusted workload in
`cattle-system`. This is why the finding stays reported and no registry pin
suppresses it.

## Why the current state is the safe local default

- Narrowing the binding to `cattle-globalrole-admin` (or any derived role) keeps
  effectively the same authority while making the grant harder to audit, and it
  cannot satisfy the first-start CRD writes on its own.
- Auto-registering the exception was rejected: the identity is reusable in
  principle and the binding is not provably minimal.
- Leaving the finding blocking preserves accurate visibility. Auto-mutating RBAC
  is the higher-risk action.

## Offline verification

These assertions must pass. If upstream ever changes them, this analysis is
stale and must be redone rather than edited in place.

```console
$ uv run python -m pytest -q tests/fast/test_rancher_manifest_residuals.py
$ uv run python -m ci.quality.charts 2>&1 | grep cluster-admin-role-binding
deploy/argocd/apps/rancher.yaml:1: [cluster-admin-role-binding] target rancher-0
```

The rendered binding and the narrowed hook bindings are pinned offline, at the
same `--kube-version 1.36.0` the gate uses, so this document stays honest if the
vendored chart changes:

```console
$ helm template rancher charts/rancher --namespace cattle-system --kube-version 1.36.0 \
    --values deploy/platform/rancher/values.yaml
```

A future chart change that narrows the server binding will fail the test and
force this document to be revisited.

## Next step

The narrow, upstream-compatible experiment is to render the server chart with
`--set rbac.enabled=false` and a reviewed local `ClusterRole` in this repo, then
run the offline contract test and the Rancher-related
component tests. If any first-start write is denied, the experiment fails
offline and the current state is justified empirically. Do not apply RBAC
changes to a live control plane to learn this.
