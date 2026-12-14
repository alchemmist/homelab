# Kosm sandbox

The `kosm` Argo CD Application manages the controller in `kosm-system` and
the API and rootless BuildKit worker in `kosm-test`. The [base kustomization](kustomization.yaml)
includes the worker manifests from [`deploy/kosm-buildkit`](../kosm-buildkit).
The [activation overlay](../kosm-active/kustomization.yaml) includes the base
and inherits those worker resources.
Kubernetes schedules the worker on an amd64 node.
The worker uses bounded resources and an ephemeral build cache.

BuildKit uses an internal ClusterIP Service. The network policy allows
incoming requests from the Kosm API, and cert-manager generates the private
CA and the server and client certificates. The API reads its client
certificate from `kosm-buildkit-client` and the worker address from
`kosm-builder`. Use the pilot only with trusted Dockerfiles because the
rootless worker runs without a separate process sandbox for each build.
Argo applies the bootstrap issuer, CA, signing issuer, and leaf certificates
before the worker. Kubernetes waits for the required server Secret mount.
A server leaf renewal uses the same CA. Roll the worker through Argo to load
its new server certificate. The API launches a new BuildKit client for each
build and reads the mounted client certificate and CA on each invocation.

Treat a root CA change as a coordinated maintenance step. Pause builds,
replace the CA through the operator's certificate procedure, explicitly
reissue both leaf certificates, and confirm the two Secrets contain the same
new CA before restarting the worker. Check a build over mutual TLS before
resuming the API.

## Enable the API

1. Confirm the Authentik blueprint applied and add approved users to
   `kosm-developers`.
2. Provision `kosm-harbor-build` from a project-scoped pull/push robot and
   `kosm-harbor-pull` from a pull-only robot. Both are
   `kubernetes.io/dockerconfigjson` Secrets in `kosm-test`.
3. Check that the BuildKit certificates are ready and its Service has a ready
   endpoint. The worker must be able to reach Harbor and the public package
   sources used by application Dockerfiles. The policy permits public TLS
   addresses, including all three entrances in the managed Harbor DNS
   record. This repository declares no private Harbor alias. Before enabling
   the API, verify the registry HTTPS path from the worker on the cluster's
   DNS view. An anonymous `/v2/` request should receive the Harbor
   authentication challenge over trusted TLS. If the name resolves to a
   private address, add a narrowly scoped TCP/443 rule for the verified
   registry endpoint.
4. Remove the zero-replica patch once these prerequisites are ready. Verify
   the API over the private cluster route. If the activation overlay was
   previously synced, complete the deactivation procedure below first.

## Public entrance admission

The public API Ingress is present only in the activation overlay. Admit the exact API
hostname `kosm.apps.socrat.alchemmist.xyz` through the
[managed public-web procedure](../../tools/public_web_dns/README.md).
Verify the expected backend response and hostname/TLS on every eligible
entrance before publishing the name. The two pilot names check the entrance and the initial end-to-end deployment.

Run the read-only admission probe from the repository root after installing
the candidate routes and trusted certificates on the entrances. It connects
to the fixed entrance IPs and checks the requested hostname against TLS,
the API's `204` readiness response, and the test fixture's exact `Hello world`
body. The test fixture is fixed for this probe. Changes to ordinary app copy
do not affect admission.

```sh
uv run --locked python -m tools.public_web_dns.kosm_preflight
```

The probe does not turn on the public Ingress or write the DNS zone. The managed wildcard supplies the pilot hostnames and subsequent service names.

For general app deployment, admit the sandbox suffix once. Publish the
managed wildcard `*.apps.socrat.alchemmist.xyz` only after a common sandbox
route and canary pass TLS and backend checks on each eligible entrance.
Provision the wildcard certificate with DNS-01 for the shared ingress.
Kosm already derives each host from `service.name` in the repo manifest.
The DNS selector supports this opt-in owner and probes the reserved Kosm API
hostname. Keep the owner out of the production cohort until the shared
entrance passes admission. New services then require no individual DNS
records or Homelab pull requests. Keep exact-name overrides available for
infrastructure hosts.

The API image runs as UID/GID 65532, matching the API Pod's `fsGroup`.
The group can read the mounted registry config with mode 0440. Kubernetes
uses `imagePullSecrets` for image pulls, so the controller has no mounted
Harbor credential.

### Commission the shared wildcard

After the activation PR merges, run the rollout from the Homelab root with an
authorized Socrat kubeconfig and the configured Ansible inventory. Set up
`kosm-acme-update` first and deploy the Kosm release that reserves `canary`.
For a sudo password prompt once at startup, run:

```sh
./tools/public_web_dns/activate_kosm.py --ask-become-pass
```

Omit `--ask-become-pass` if Ansible already has sudo access. The command
checks readiness, applies CoreDNS on one writer at a time, waits for the
wildcard certificate, verifies both reserved hosts on every entrance, then
publishes and verifies DNS. It stops at the first failed stage. Use the
steps below to locate the failure before rerunning.


1. Create the `kosm-acme-update` Secret once in `kosm-test`. The
   TSIG key authorizes only TXT updates at the Kosm challenge name.
   Generate it directly into the Secret using an authorized cluster context.

   ```sh
   openssl rand -base64 32 | tr -d '\n' |
     kubectl -n kosm-test create secret generic kosm-acme-update --from-file=secret=/dev/stdin
   ```

2. Argo CD syncs `kosm` from [the activation overlay](../kosm-active) and
   `shared-entry-private` from [the suffix routing overlay](../public-web/kosm-stage).
   The Moscow and NL fronts have the same suffix enabled. Argo also applies
   the namespaced Issuer and the internal RFC2136 Service. Confirm its
   ClusterIP `10.43.212.53` is available before rollout. After sync, wait
   for the Service to have a ready endpoint and follow the
   [challenge routing procedure](../../tools/public_web_dns/README.md#publish-the-kosm-acme-challenge).
   Wait for the API to become ready and for `Certificate/kosm-wildcard-tls`
   to report `Ready=True`. On reactivation, confirm Argo recreated
   `Ingress/kosm-public-api` in `kosm-test`.
3. Check `kosm.apps.socrat.alchemmist.xyz` and
   `canary.apps.socrat.alchemmist.xyz` on each eligible entrance using its
   fixed IP and the hostname as TLS SNI. Verify that the served certificate
   is trusted and covers both names through the wildcard SAN
   `*.apps.socrat.alchemmist.xyz`. Both health probes must return `204`.
   Stage the test app for the full preflight and require
   `hello.apps.socrat.alchemmist.xyz` to return its own response. Check an
   unrelated hostname to confirm it retains its route.
4. After admission, apply the reviewed managed cohort to the selector and
   all authoritative writers using the
   [managed DNS procedure](../../tools/public_web_dns/README.md).
   The cohort is tracked in Git, and the authority rollout is an operator
   step. Verify the wildcard and unrelated exact names on every authority
   before handing the API URL to CLI users.

### Deactivate the public API

Keep automated pruning disabled. Returning to the base scales the API to zero
while leaving the previously applied public Ingress in the cluster.

1. Point the `kosm` Application back to `deploy/kosm` through Git. Wait for
   Argo CD to sync that revision and confirm the API Deployment has zero
   replicas and no running API Pods.
2. Remove only the stale API Ingress and wait for its deletion. Confirm the
   final command prints no resource. A failed command does not confirm absence.

   ```sh
   kubectl -n kosm-test delete ingress kosm-public-api --ignore-not-found --wait=true --timeout=60s
   kubectl -n kosm-test get ingress kosm-public-api --ignore-not-found -o name
   ```

3. After confirming the Ingress is absent, use a Git change to set the base
   API replica patch to `1`. Wait for Argo CD to sync and the API to become
   ready. Confirm the Ingress is still absent. With
   `kubectl -n kosm-test port-forward svc/kosm-api 18080:80` running, request
   `http://127.0.0.1:18080/healthz` and require HTTP `204`.
4. While the private API is running, set `entrance_ip` to each eligible
   external entrance IP (HOME, Moscow and NL as applicable) and run the
   command once per IP. Get the addresses from the
   [managed DNS selector](../../tools/public_web_dns/round.py).
   `--resolve` sends the real Host header and TLS SNI and bypasses DNS caching
   and failover.

   ```sh
   curl --noproxy '*' --max-time 10 --include \
     --resolve "kosm.apps.socrat.alchemmist.xyz:443:${entrance_ip}" \
     https://kosm.apps.socrat.alchemmist.xyz/healthz
   ```

   Confirm each entrance has no route to the Kosm backend for that hostname.
   Expect the entrance's unrouted response. If TLS fails or the entrance
   cannot be reached, inspect its route configuration and retest before
   accepting the result. A timeout, a backend error or a probe performed
   while the API is scaled to zero does not establish that the route is gone.

### PostgreSQL on pg-internal

The active API accepts one PostgreSQL binding per service on `pg-internal`.
Use a Kosm CLI with PostgreSQL support and add this to the service manifest:

```toml
[postgres]
enabled = true
cluster = "pg-internal"
```

The application receives `KOSM_POSTGRES_DSN` and a mounted CA. Never log the
DSN. Retention defaults to `retain`: destroying the service disables login
but preserves data. Set `retention = "delete"` inside `[postgres]` only for
disposable previews, before the first binding. The policy cannot be changed
in place. Application migrations remain the service owner's responsibility.

The system controller watches `kosm-test` and inherits the promoted image digest.
Never mount provisioner credentials in `kosm-test`: developers can read Secrets
there. Treat workloads and developers in this namespace as mutually trusted.
Keep the `kosm-test` Deployment in Git at zero replicas after cutover: it is
still the Kustomize image source. Removing it breaks the overlay build. Require
both rendered controller images to match the promoted `@sha256:` reference.
The admission policy applies only to its service account. It cannot change a
CNPG Cluster or request deletion of a retained Database. This does not confine
SQL `CREATEROLE` to a prefix; the provisioner is a trusted platform identity.

#### Commissioning and recovery

For a fresh installation, keep both controllers stopped and omit the API
allowlist until the checks below pass. Do not repeat the handoff on a running
installation.

1. Verify the PostgreSQL CRD fields from homelab #1008, both controller image
   digests, the policy binding and empty admission policy type warnings. Use
   server-side dry runs as the system controller to verify that a correctly
   named empty Database is admitted and that a wrong owner, another cluster,
   custom template or deletion of a retained Database is denied.
2. Provision `kosm-system/kosm-harbor-pull` with pull-only access. Create the
   `postgres/kosm-provisioner-internal` basic-auth Secret with username
   `kosm_provisioner` and a fresh random password through the secret manager.
   Enable `kosmProvisioner` on the postgres-platform Application in Git.
   Verify the login attributes, TLS-only access to `postgres`, execution of
   `pg_control_system()` and the effective HBA order before broad host rules.
3. Run two disposable preview identities from the workload network. Require
   verified TLS to each matching database, denial to each other, `postgres`
   and unrelated databases, and rejection of plaintext. Check the same rules
   for controller-side login probes. Do not infer success from the chart.
4. Store `config.json` and `internal.crt` in `kosm-system/kosm-postgres`.
   Use the upstream operator JSON keyed by `pg-internal`, namespace `postgres`,
   host `pg-internal-rw.postgres.svc`, port 5432, `caFile` `/etc/kosm/internal.crt`
   from the public `ca.crt` of `pg-internal-ca`, the actual SQL system identifier
   as `systemId`, provisioner user and password, and an independently backed-up
   random 32-byte key encoded as hex. Set `sameUserIsolationVerified` only
   after the negative tests pass. Never copy a CA signing key.
5. In separate Git rollouts stop the workload controller, confirm all old pods
   exited, then start the system controller. Keep the API allowlist unset.
   Test two disposable KosmServices with real CNPG reconciliation. Verify
   independent writes, isolation, row persistence on redeploy, disposable
   deletion and retained session revocation. Then set `KOSM_POSTGRES_CLUSTERS`
   to `pg-internal` on the API. To pause new requests remove the API allowlist;
   preserve the system controller and credentials for existing finalizers.

For another existing cluster repeat the checks with its own HBA, role, key,
CA, writer and system identifier. Extend the Cluster read list, admission
policy and ingress before allowing its name. Never adopt existing databases.

### ACME DNS worker budget and restart acceptance

The authoritative-only `kosm-test/kosm-acme-dns` serves one challenge zone.
With a 250m CPU limit, BIND still detected 16 host CPUs and started 16 workers
(50 process threads). The container repeatedly hit its 128 MiB memory limit.
Use `named -n 1` to bound worker allocation independently of placement. This
is not a cap on all threads or proof that memory growth has stopped.

This Deployment uses Recreate and its dynamic journal is on `emptyDir`.
Before merging a Pod template change, confirm no active Kosm ACME order or
challenge and a Ready wildcard with renewal headroom. Expect a short gap
in challenge answers and loss of transient TXT records on Pod replacement.
Do not force issuance, delete a challenge or rotate credentials to test it.
After reconciliation, check the new Pod's startup worker count, TCP SOA
readiness, Service endpoint and wildcard status. Compare RSS and working
set over at least 24 hours, check for new OOM terminations and verify the
next natural renewal. If answers regress, revert through Git under the same
order gate; reverting does not restore an old journal.
