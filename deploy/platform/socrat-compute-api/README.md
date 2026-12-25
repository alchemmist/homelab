# Private Socrat Compute canary API

Manual sync only. This is the fixed report probe, not a general runner. Keep hosted CI.
The API has no Service or Ingress. Use an authorized loopback-only port-forward.
The dispatcher can create Jobs in the canary, so its credentials are privileged
within that sandbox. Never give these credentials to a workload or PR.
The dispatcher can delete any Job and read any Pod log in `socrat-compute-canary`.
Labels are not an authorization boundary. Keep unrelated workloads and sensitive
output out of this dedicated namespace.

## Before first sync

1. Verify Kueue, `sc-canary`, `compute` and the existing canary isolation and quotas.
2. From the merged revision apply only `bootstrap.yaml` with server-side apply.
   Verify the restricted namespace and ingress deny policy before adding credentials.
3. Provision `registry` (dedicated pull-only Harbor identity) and `compute-tokens`
   (`token.json` with one random 256-bit `probe` bearer) in `socrat-compute-api`.
   Keep both outside Git and shell arguments. Rotate by replacing secrets and restarting
   the controller after draining. Never use a push identity.
4. Review the rendered resources, then sync only `socrat-compute-api` without prune.
   The local-path claim binds at first scheduling. Verify node placement, bound claim,
   one ready replica, cross-namespace RBAC and absence of external endpoints.
5. Verify unauthorized requests fail and an authenticated duplicate submission reuses
   the same ID across a controller replacement. Check Kueue admission, final report
   and eventual zero Job count after TTL. Health alone does not test the dispatcher.

Stop submissions and drain before rollback. Suspend the controller and revoke the
binding via Git. Do not delete the namespace, claim or ledger. The local SQLite
ledger is not replicated; never scale above one replica or move to another node.
