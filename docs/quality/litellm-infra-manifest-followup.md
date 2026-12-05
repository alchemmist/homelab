# LiteLLM infrastructure manifest follow-up

Scope: the `litellm-infra` owner row in PR #494. No gate, rule, policy
suppression, or cross-owner workload declaration was changed.

## Changes and offline evidence

The branding Nginx container now has a liveness probe on its existing `/health`
endpoint; the endpoint is already the readiness signal and returns from the
Nginx server. The existing asset-presence init container only reads its mounted
assets, so its root filesystem is now read-only. The rendered-chart regression
checks assert both properties.

A second test renders the actual vLLM, LiteLLM, monitoring-llm, and
litellm-infra charts into their Argo destination namespace and composes their
objects. It verifies that the `vllm-gateway-only` target selects the separately
owned vLLM Pod, its peer selector matches the rendered LiteLLM Pod, and the
allowed port is TCP/8000. It also verifies that the monitoring policy targets
that vLLM Pod and retains the configured Prometheus namespace/pod selector.
This establishes selector relationships from current source renders only; it
is not a CNI/API-server policy simulation, runtime reachability test, or
justification to widen either policy.

## Residual owner decisions (not fixed or waived)

1. **Cross-release NetworkPolicy finding(s):** the standalone manifests target
   inventory omits some separately owned releases, so the composed render
   proves the selectors have real current matches. The manifests gate still
   reports its findings; no checker suppression was added. Before changing
   policy or claiming its effective behavior, obtain an offline test of
   additive NetworkPolicy semantics for the actual CNI and validate both
   allowed gateway/Prometheus flows and denied unrelated sources. No production
   traffic test is authorized here.
2. **Branding isolation / peer matrix:** the branding Service is consumed by
   the separately owned LiteLLM release and exposed through the existing
   branding ingress. A NetworkPolicy needs an exact ingress-controller source
   identity and any required probe clients, plus an egress decision. Those
   identities and CNI enforcement have not been verified in this offline
   change. Do not add guessed peers or a default-deny policy. Approval/evidence
   required: a composed render tying the current ingress route and LiteLLM
   client to their real Pod selectors/namespaces, plus positive and negative
   policy tests for both paths.
3. **Branding init-container CPU/memory requests:** do not copy the Nginx
   container's 10m/16Mi request to a shell/test init container without
   measurement. Required decision/evidence: observed or benchmarked startup
   CPU and memory floors for the actual image/asset check, then an owner-approved
   request that preserves startup under node pressure. No limit/request was
   fabricated.
   The `require-existing-branding` gate was bounded from the Nginx container once
   and reverted (`e5ce24c1c` -> `8543070a5`) precisely because this instruction had
   already declined to fabricate the value; the finding is unchanged.
4. **`use-namespace` on the `litellm` release, and the `unset-*-requirements`
   pair on its Helm test Pods.** This item previously blamed "upstream half-pinning"
   and deferred it to a fork-vs-upgrade decision. Both halves were wrong, measured
   with the harness's own `render()`/`kube_lint()` on target `litellm-0` (namespace
   `llm`, 8 objects):

   - `charts/litellm` **is** a Homelab-authored surface. It is a tracked in-tree fork
     with a reviewed local-extension patch,
     `deploy/platform/litellm/fork/helm-tests-and-namespace.patch`, which already adds
     `namespace: {{ .Release.Namespace | quote }}` to `ingress.yaml`, `service.yaml`, the
     `-helm-test` ServiceAccount and both test Pods, and reverses cleanly against
     `charts/litellm/upstream-file-sha256.json`. There is no pending decision blocking
     an addition to it.
   - The finding is **not** the half-pinning. `kube-linter` resolves namespace per object
     by falling back to the render namespace, so it reports the literal `"default"` only
     for defaults targets; rendered into `llm` the release reports 0. Pinning only
     `Deployment/litellm` clears the finding (1 to 0, 38 findings unchanged); pinning
     only `ServiceAccount/litellm` does not clear it and **adds**
     `non-existent-service-account`. So "the main ServiceAccount and the Deployment are
     the problem" is not what the rule reports, and `dangling-service` is not the risk
     here.

   Kept open on a narrower and honest basis: clearing it is a metadata-only edit (adding
   `metadata.namespace` to the `Deployment/litellm` manifest, not a change to the running
   container or its pod spec) plus the fork patch, the byte-exact upstream-digest test
   (`test_vendor_preserves_every_upstream_file_after_reversing_local_extensions`) and the
   `litellm` render pin, to change one finding that is invisible in the deployed
   namespace. `README.vm105.md` already routes that work to "review the remaining local
   extensions" on the next upgrade. Full measurements in
   `docs/quality/use-namespace-residuals.md`.
   The `unset-*-requirements` findings name `litellm-test-connection` and
   `litellm-env-test` under `templates/tests/`, which are `helm test` Pods off the
   deploy path, and are declined for the same measured-floors reason as item 3.

These residuals preserve the current working service contract and are not
claims that the remaining findings have been resolved.
