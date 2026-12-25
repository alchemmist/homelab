# Private Socrat Compute canary API

Manual sync only. This is the fixed report probe, not a general runner. Keep hosted CI.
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
