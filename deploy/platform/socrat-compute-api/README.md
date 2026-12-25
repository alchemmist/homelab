# Private Socrat Compute canary API

Manual sync only. Only the fixed report and mutation probes are enabled. Keep hosted CI.
The API has no Service or Ingress. Use an authorized loopback-only port-forward.
The dispatcher can create Jobs in the canary, so its credentials are privileged
within that sandbox. Never give these credentials to a workload or PR.
The dispatcher can delete any Job and read any Pod log in `socrat-compute-canary`.
Labels are not an authorization boundary. Keep unrelated workloads and sensitive
output out of this dedicated namespace.
The dispatcher polls labeled Jobs, creates Jobs and deletes individual Jobs
without waiting. `kubectl logs job/...` resolves the Job and its Pods. Job watch
and collection deletion are unnecessary; the cluster TTL controller handles expiry.

## Before first sync

1. Verify Kueue, `sc-canary`, `compute` and the existing canary isolation and quotas.
   Require `WaitForFirstConsumer` on `local-path` and confirm the provisioner
   supports `socrat-0`. After binding, compare the PV node affinity with the Pod
   selector before submitting probes. Stop on mismatch; never recreate the claim.
2. From the merged revision apply only `bootstrap.yaml` with server-side apply.
   Verify the restricted namespace and ingress deny policy before adding credentials.
3. Provision `registry` (dedicated pull-only Harbor identity) and `compute-tokens`
   (`token.json` with one random 256-bit `probe` bearer) in `socrat-compute-api`.
   Keep both outside Git and shell arguments. Rotate by replacing secrets and restarting
   the controller after draining. Never use a push identity.
4. Review the rendered resources, then sync only `socrat-compute-api` without prune.
   Keep token automount disabled on the ServiceAccount and explicitly enabled on
   the controller Pod. Check the admitted Pod for the projected token at the
   kubeconfig `tokenFile` path. Never print the token or copy it into the ConfigMap.
   The local-path claim binds at first scheduling. Verify node placement, bound claim,
   one ready replica, cross-namespace RBAC and absence of external endpoints.
   Confirm the kubelet readiness probe succeeds with ingress denied. Separately
   forward port 8080 to `127.0.0.1` only and check `/healthz` through the tunnel.
   Stop if either check fails; do not relax the ingress policy.
5. Verify unauthorized requests fail and an authenticated duplicate submission reuses
   the same ID across a controller replacement. Check Kueue admission, final report
   and eventual zero Job count after TTL. Health alone does not test the dispatcher.

## Ledger capacity

Before each small probe batch, check the ledger directory size (including SQLite
side files) and node disk headroom on `socrat-0`. The 1 Gi request is not a
local-path quota. Stop submissions at 800 MiB, on disk pressure or if usage is
unknown. Job TTL does not prune SQLite history. Drain and arrange a verified
backup and capacity review before resuming; do not truncate the ledger.

## Maintenance and rollback

Before cordoning or draining `socrat-0`, stop submissions and drain active Jobs.
Expect API downtime during node maintenance. After uncordoning, verify the same
volume, readiness and duplicate ID reuse before reopening submissions.

Stop submissions and drain before rollback. In `controller.yaml`, set the
Deployment to `replicas: 0` and replace the `queued-controller` RoleBinding's
subject list with `subjects: []`. Merge and manually sync `socrat-compute-api`.
Keep the binding manifest: without prune, removing it leaves live access intact.
Verify zero controller Pods and an empty live subject list. As an authorized
operator, confirm both checks return `no`:

```sh
sa=system:serviceaccount:socrat-compute-api:controller
kubectl auth can-i create jobs.batch -n socrat-compute-canary --as="$sa"
kubectl auth can-i get pods --subresource=log -n socrat-compute-canary --as="$sa"
```

Do not delete the namespace, claim or ledger. The local SQLite
ledger is not replicated; never scale above one replica or move to another node.

## Bounded mutation pilot

Controller source revision `68abce85e57b22e6c37cf89e264d99172a115320` preserves the
original `report` revision and adds `mutation` at Monori commit
`7b0a95949711c14afd8353eaa9f769d6f34408ad`. No source, scripts, images or new
credentials are supplied by the caller. The task runs the fixed `card_from_metadata`
function from `server/app/value_types.py` in an isolated Python interpreter.
The public Python base must be available to the node by digest:
`docker.io/library/python@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7`.
No Harbor credential is mounted into the Job. The existing ceiling of one Job,
100m CPU, 64 MiB memory and 32 MiB ephemeral storage still applies.

Drain before the targeted manual sync. Verify the same ledger and both templates.
Submit `mutation` once with a fresh idempotency key and the exact Monori revision.
Expect eight targeted mutations killed (ambiguity, prefix, spacing, length,
boundary, mask, bullet and duplicate). Baseline errors are infrastructure failures;
survivors are quality failures. This is not a mutmut or full-project score.
Check the authenticated `GET /v1/stats` on the same loopback tunnel for per-state
counts and observed mean wait, run and total seconds. Short Jobs may have no
observed running state; missing timings are not zero. Confirm quota release after
TTL. To revert this upgrade, drain and revert the digest in Git before syncing.
