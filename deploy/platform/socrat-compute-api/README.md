# Socrat Compute canary API

Client: [Socrat Compute GitHub Action](../../../services/socrat-compute/README.md).

## HOME machine endpoint

`https://compute.socrat.alchemmist.xyz` is a static HOME-only machine host,
not a member of the managed browser cohort. The dedicated `sharedweb` TCP
route matches only this exact SNI. It limits connections to 16 per listener,
uses the local namespace Service and passes TLS through unchanged. No shared
HTTP graph, Authentik exception, cross-namespace backend or new listener.
Only the two matching kube-system Traefik Pods may connect to gateway TCP
8443. The application still enforces the scoped bearer and path allowlist.
No caller IP headers are trusted. Never send the bootstrap credential here.
Only submit, status and cancellation are exposed. Keep administration, logs,
statistics and port 8080 private. No CI credential or untrusted PR execution.

For rollback remove only `compute-home` IngressRouteTCP after reverting its
Git declaration, then withdraw its ingress allowance and middleware. Verify
external denial before changing TLS. Argo sync without prune will not delete
these objects. Keep the private deny policy, ledger and HTTP-01 renewal path.
`edge/transport.yaml` and `edge/passthrough.json` are unused multi-site design
artifacts. Do not apply them with the HOME-only route.

## Current certificate boundary

The gateway mounts `compute-public-tls` as a directory. Only the API has the
ledger, Kubernetes identity and bootstrap bearer. The production Issuer and
Certificate are managed by the manual Compute Application. Preserve the HTTP-01
filter, solver Service and policies during renewal. The DNS record is HOME-only.
The private rehearsal instructions below are historical, not a publication path.

On 2026-12-26 all four DNS writers agreed. All three authorities returned one
HOME A record over UDP and TCP. Cloudflare and Quad9 agreed. Staging issuance
succeeded; its Certificate was removed before production issuance to prevent
competing renewals. The production chain and SAN verified against system trust.
First expiry: 2027-03-26 00:28:38 UTC. First scheduled renewal: 2027-02-24
00:28:38 UTC. Check Certificate readiness and the live served fingerprint after
projection; a TCP readiness check does not verify TLS or a future renewal.
Never roll back to the private leaf while a public SNI route exists.

## Historical private pilot

Manual sync only. Only the fixed report and mutation probes are enabled. Keep hosted CI.
Only the TLS gateway has a ClusterIP. No Ingress or ingress allow rule. Use an authorized loopback-only port-forward.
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
   Require a Ready public Certificate before starting the gateway. The private Secret is only for isolated rollback.
4. Review the rendered resources, then sync only `socrat-compute-api` without prune.
   Keep token automount disabled on both the ServiceAccount and Pod.
   Only the API container receives the explicit service account projection. Check the admitted Pod for the projected token at the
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

## Scoped credentials (private rollout)

Controller revision `6f29ee2e09375868834ee7d52d99455a71e716ce` adds the
`api_tokens` table to the existing SQLite ledger on startup. It does not expose
a management API. The namespace remains ingress-denied. Keep the
bootstrap bearer private. No CI secret, public route or Authentik change is part
of this rollout.

Drain before the targeted manual sync. Verify ledger continuity, existing report
lookup and the admission limits. Run credential management only as a trusted
operator inside the controller, never inside a workload or a CI job. The module
`python -m compute.tokens probe` accepts these subcommands:

- `issue NAME --template mutation --days 30` creates one 256-bit bearer. Only a
  digest is retained. The output must go directly into private storage using a
  non-interactive pipe, without shell tracing, terminal output or command-line
  secret values. Never run this through a logging wrapper.
- `list` shows metadata including expiry and approximate last use, not secrets.
- `revoke NAME` disables subsequent requests, not running work. Rotate by issuing
  a different name, switching clients, verifying and revoking the old name.
  Names cannot be reused. Maximum lifetime is 90 days.

Test with a disposable token over a loopback-only forward: mutation allowed,
report rejected, other templates hidden from logs, cancellation and statistics.
Revoke and verify 401. Tokens cover all jobs of their authorized templates in
a project, not just jobs submitted by one token. Do not share projects across
trust boundaries. Restoring an old ledger can undo revocations: keep ingress
closed and revalidate grants before service recovery.

For rollback drain and revert the image digest in Git. The previous controller
ignores the additive table and accepts the original bootstrap key. Preserve the
ledger. A future HTTPS gateway must reject bootstrap credentials and enforce
request limits before opening any ingress.

## Private HTTPS rehearsal

Before syncing this revision, provision `compute-private-tls` in the API namespace
as a `kubernetes.io/tls` Secret with `tls.crt` and `tls.key`. Use a separate
short-lived private test certificate for `compute.socrat.alchemmist.xyz` only.
Generate the key in private temporary storage, submit by stdin without logging
and retain only the public certificate locally for pinning. Never reuse an edge
key. A missing Secret blocks the Recreate rollout. Verify the certificate SAN,
matching key and expiry before draining and manually syncing without prune.

The gateway terminates TLS on 8443 in the same Pod. It has read-only TLS and
configuration mounts and separate scratch, no access to the ledger, API identity,
bootstrap credential or controller scratch. Containers share the Pod network and
are not separate trust domains. Check both containers ready and verify an API
submission still works after projected token renewal. Keep the existing deny-all
ingress. There is deliberately no DNS, Ingress or public route change. The ClusterIP maps only TCP 443 to 8443.

Forward 8443 to loopback only. Verify the hostname and pinned certificate using
an explicit client address override, never insecure TLS. Test POST `/v1/jobs`
and GET/DELETE for an exact job ID. Stats, logs, health and query strings must
be inaccessible on this listener. Verify bootstrap-shaped credentials fail with
401, template violations with 403 and oversized bodies with 413. Use a disposable
mutation grant and revoke it even if a test fails. The controller still checks
scope, expiry and revocation. Limits are global per Pod, not per caller.

This listener is for operator rehearsal only. Nginx selects a fixed file pair for the exact SNI and caches it for up to five seconds.
Rotate the private Secret before expiry, wait for kubelet volume projection and
verify the new fingerprint on a fresh handshake. TCP readiness does not prove TLS. For rollback, revert the gateway change in Git,
drain, sync only the controller application without prune and verify the original
private endpoint. Preserve the ledger. Do not publish this rehearsal certificate.

## Edge rollout history

The production Issuer, Certificate and HOME TCP route group are rendered. Never apply the directory recursively. The
private Service must have one ready EndpointSlice address on port 8443 and no
other ports. Verify kube-proxy and NetworkPolicy behavior before admitting traffic.
The gateway requires SNI and HTTP Host `compute.socrat.alchemmist.xyz`.

1. Review the dedicated machine hostname in the entrance inventory, authoritative
   DNS and all regional SNI owners. Do not reuse the MCP or Authentik exceptions.
   Verify exact HTTP-01 solver reachability on all public addresses before an
   order. The restricted API namespace and default deny require a separate
   admission check for solver Pods and a solver-only ingress policy. Never open
   port 8080. Keep client traffic disabled until issuance succeeds.
2. `edge/certificate.yaml` requests a separate cert-manager leaf and rotates its
   key at renewal. Do not overwrite `compute-private-tls`. Require Ready, verify
   SAN, chain, remaining lifetime and renewal timestamp before a reviewed volume
   switch to `compute-public-tls`. Mount the entire Secret, not a subPath. Verify
   the served leaf over loopback and monitor renewal and served expiry separately.
3. Review both halves of `edge/transport.yaml` together. Only selected entrance
   Pods may reach gateway TCP 8443. Verify other sources and port 8080 are denied.
   The proposed `edge/passthrough.json` is a standalone file-provider fragment,
   not a replacement for the shared HTTP graph. Test it with the pinned entrance
   runtime and exact SNI, connection limits and adjacent-host parity before routing.
   No edge TLS termination or bearer logging. Verify unauthenticated denial on
   each address, then use a disposable grant before enabling any CI secret.
4. Disable routing first on failure, withdraw the specific ingress allowance and
   verify isolation. Keep HTTP-01 renewal reachable while the name is delegated.
   Restore private TLS only after public routing is disabled. Preserve all other
   hosts, the ledger and the deny policy. Never use blanket pruning.

### HTTP-01 admission rehearsal

Keep the solver policy and staging resources outside the rendered application. The existing cluster issuer does not specify
`serviceType`; cert-manager otherwise defaults to NodePort. The proposed local
Issuer requests ClusterIP only, with an independent account Secret and an exact
DNS selector. The selector is not an authorization boundary. Restrict changes to
Issuer, Certificate and CertificateRequest resources to trusted operators.

The policy targets only the labeled solver on TCP 8089; `2918976422` is the
unsigned decimal Adler-32 of the lowercase hostname, matching cert-manager
v1.21.3. The two /32 sources are regional node paths from the existing fleet
challenge policy, not authenticated Pod identities. Recheck them before rollout.
The solver needs no egress. The controller does not match the solver selector.

Server dry-run of the resources and a representative restricted solver Pod does
not test the generated Ingress or regional reachability. In particular the
Moscow Kubernetes Ingress provider watches only `blog`; do not assume it will
see the generated Ingress. Trace the HTTP path and prove a disposable exact
challenge response from HOME, Moscow and NL, including rejection of a wrong
host and token, before enabling an ACME order. Do not widen a shared provider
watch or publish a catch-all. Verify staging issuance and cleanup with separate
account and leaf Secrets before requesting production issuance. Never mount a
staging key on the public gateway.

### Moscow file-provider candidate

`computeHttp01` defaults to false. Do not enable it in the automated Moscow
Application until the separate rehearsal is reviewed. With the opt-in, the
existing file provider forwards GET requests for the exact Compute host and
one 22–128 character base64url challenge segment to the same filtered
`compute-challenge.traefik-edge` Service as HOME and NL. No controller port, redirect or SNI rule
is added. The solver must still validate the exact token and original Host.
This stable Service selects all labeled solver Pods for this name: serialize
staging and production orders. Require exactly one ready endpoint during a
challenge and none at rest. Never label the controller as a solver.

For rehearsal, first test the rendered rule offline. Before live admission,
review the temporary synthetic responder and HOME/NL challenge bridge, check
regional source paths, and verify default-deny coverage. Require exact bytes
on the chosen path and denial for adjacent tokens, other hosts, POST, nested
paths and `/v1/jobs` at all three addresses. Remove the rehearsal Ingress and
responder, verify no remaining endpoints or challenge response, and keep the
Moscow opt-in disabled on failure. Do not activate the API during this rehearsal.

### Bounded public HTTP-01 witness

The NL listener watches `traefik-edge`, not the API namespace. HOME and NL
use a dedicated web-only challenge prefix there. The bridge drops request
headers and bodies, pins Host, permits GET only and forwards to the stable
solver Service. The pinned solver also answers POST when reached directly.
Keep the generated solver Ingress on the intentionally unclaimed class
`compute-solver-internal` so it cannot take precedence over the filter. Stop
if any provider starts watching this class. The solver policy also excludes
direct HOME/NL access. Moscow uses the separately gated GET-only rule to reach the same filter.
Only the filter may reach the stable solver Service. A direct Moscow route
returned 502 or timed out without endpoints during the first rehearsal.

After explicit review, perform only this staged rehearsal from `edge/`:

1. Verify the three IPs against `deploy/public-web/entrances.yaml`, no DNS
   publication, no existing Compute Challenge or matching solver Pod, and no
   object name collisions. Run `bash check-witness.sh absent`. Redirects are
   recorded without following them; a timeout or 5xx is not absence evidence.
2. Create `solver-policy.yaml`, then `solver-service.yaml`. Verify no endpoints.
   Create the policy from `challenge-bridge.yaml` before its ConfigMap, Deployment
   and Service. Verify readiness, then create its Ingress last. No recursive
   apply. No Issuer, Certificate, TLS, transport policy or gateway change.
3. Require a separate reviewed Moscow opt-in before claiming three-site success.
   Create `witness.yaml` only for the test. This is the pinned solver binary
   with a public dummy response, no API identity and a 240-second deadline.
   Confirm the sole ready endpoint is the witness Pod UID, then run
   `bash check-witness.sh present` from independent vantage points. Require
   exact bytes without redirects on the positive case. Record regional errors
   separately. Do not retry by expanding provider scopes or network access.
4. Even on failure delete only the temporary witness by verified identity,
   check zero ready solver endpoints and rerun `bash check-witness.sh absent`.
   Disable any Moscow opt-in before withdrawing its Service. For teardown
   remove the specific bridge Ingress first, then its Deployment, Service,
   ConfigMap and policy, and finally the solver Service and policy. Do not
   delete pre-existing resources. Do not prune either namespace.

### HOME-only DNS publication gate

`compute.socrat` is a static HOME A record, not a member of the managed
failover cohort. Installing the renderer publishes the name even if HOME is
down. This is not a DNS or HTTPS availability guarantee. Require the witness
checks above and explicit authorization before publication. Keep the machine
API closed during staging issuance. Never expose the private certificate.

From `ansible/`, use `ansible-playbook playbooks/compute-dns-renderer.yml
--limit socrat-N --check` with the commissioned SSH connection for that writer.
Verify the name, pinned SSH host key, existing renderer digest and active timer.
Only after review replace `--check` with `--ask-become-pass` locally. Never
put a password in Git, command arguments, a ticket or a chat. Repeat one writer
at a time (standby HOME, active HOME, Moscow, NL). No restart is required.
Check the ordinary refresh, advancing SOA, absence of duplicate A or AAAA
records and unchanged adjacent names before continuing. Verify all public
authorities via UDP and TCP and independent recursive lookups. Stop on any
mismatch; revert only the new static record in the current renderer with
reviewed hashes, never restore an old serialized zone. Do not start a CA order
until convergence. Retire this digest-specific playbook on renderer drift.

On 2026-12-26 the filtered rehearsal used witness Pod UID
`e95cb8fa-c506-4652-91e6-cab2b5a4ffcc`. From the operator workstation and
`socrat-0`, all six fixed-address GETs returned exact fixture bytes. The 30
negative controls and 36 post-deletion checks passed without following redirects.
NL redirected unrelated requests from the workstation. The witness was removed,
the stable Service had no endpoints, and the GET filter stayed in place for
issuance. This was not a public DNS test or an ACME order.
