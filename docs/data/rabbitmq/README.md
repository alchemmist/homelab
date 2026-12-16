# Socrat RabbitMQ

The [bootstrap receipt](../../records/handoffs/rabbitmq-trust-20261216.md) covers the trust stage only. The catalog requests Common; check the current Argo operation and live broker before onboarding. No application migration, uptime target, independent restore or RPO is implied. See [operational boundaries](../../platform/operational-boundaries.md). The [catalog](../../../deploy/platform/rabbitmq-platform/messaging-access.yaml) is the source of truth. Only synthetic tenants are registered.

## Placement and guarantees

| Tier | Brokers | Work and dead queues | Failure semantics |
| --- | --- | --- | --- |
| Common | 1 on socrat-0, 10 GiB | Durable classic | Node loss stops service. Disk loss can lose acknowledged publishes. Use for reconstructible work. |
| Critical | 3 on distinct socrat-0/1/5, 20 GiB each | Durable quorum | Persistent confirmed publishes require a majority. Two communicating members can keep serving. A minority cannot. |

A vhost is an ACL boundary, not a CPU, memory or disk reservation. Anti-affinity is by hostname within Critical, not by zone or across tiers. Common and one Critical member share the device on socrat-0. Exercise both workloads concurrently and block promotion on excessive fsync or confirm latency; cross-tier anti-affinity would make four brokers unschedulable on three hosts. Queue length limits are not disk quotas and local-path claims do not reserve bytes. The local-path owner maps `rabbitmq-local-retain` to the local K3s storage on 0 and 1, fast storage on 5; `local-ssd` alone only provisions on 5. The StorageClass waits for scheduling and retains PVs. Do not substitute default NFS. Broker requests total 1.75 CPU and 3.5 GiB RAM, memory limits total 7 GiB, excluding operators and observers.

A read-only preflight showed CPU/memory utilization of 18/62%, 6/61%, 34/46% on 0/1/5 respectively. That snapshot is not schedulable capacity. Compare allocated requests, filesystem headroom and inodes, physical devices, fsync p95/p99 and pairwise RTT under representative load before promotion. Measure confirm latency and throughput against the client's budget. Verify the 1–5 path **without** the relay on 0 in an approved test environment. Until then, a loss of 0 can also split the remaining majority. No automatic promotion based on Ready status.

## Ordered rollout

The three new Argo applications are manually synchronized. Check Git revisions and target only the specified application. `storage-tiers` already auto-reconciles: review the additive provisioner mapping separately before merge. Never prune CRDs, namespaces, vhosts, users, queues, Secrets or PVCs to fix reconciliation.

1. Verify cert-manager and the storage owner, upstream release assets and image availability. Sync `rabbitmq-cluster-operator` (creates `rabbitmq-system` and `rabbitmq`). Verify CRDs Established and controller available. Do not sync the topology controller yet.
2. Sync `rabbitmq-platform` at `stage: trust`. The CA delivery CronJobs project only the public `tls.crt` into `rabbitmq-system/socrat-rabbitmq-ca` and `rabbitmq/socrat-rabbitmq-broker-ca` as `ca.crt`. The latter supplies Cluster Operator HTTPS verification and Traefik backend trust. Wait for successful delivery before starting the topology operator. Compare public certificate fingerprints without dumping Secrets. The CA private key must never be copied.
3. Sync `rabbitmq-topology-operator`. Confirm webhook certificate, endpoints and deployment health. The controller adds the public CA directory to Go's trust store; do not disable verification. Upstream resources use their own namespaces. Both operators watch only `rabbitmq` and bind workload permissions there, not cluster-wide. Keep the namespace dedicated to messaging; its secrets and pods are inside the operator trust boundary. Inspect generated webhook and RBAC changes on upgrades. Verify no legacy cluster-wide workload binding exists before promotion; disabling pruning does not revoke previous grants.
4. After capacity acceptance, change catalog `stage` to `common` in Git. Sync the platform and wait for `RabbitmqCluster`, topology resources and generated Secret delivery. The topology operator owns the internal admin connection. Verify `guest` is absent, plaintext client listeners are absent and policy enforcement is active. Enable `rabbitmqTiers: [common]` in `charts/prometheus/values.yaml` in the same rollout. Verify the active OTel collector has reloaded the job before accepting monitoring.
5. Only after network and storage acceptance, change stage to `both` and `rabbitmqTiers` to `[common, critical]`. Check every quorum queue actually has three members on different hosts and that all are online. A PDB only limits voluntary disruption. Do not shrink by changing stage or deleting claims.

Read-only checks:

```sh
kubectl --context Socrat -n rabbitmq get rabbitmqclusters.rabbitmq.com,pods,pvc -o wide
kubectl --context Socrat -n rabbitmq get vhosts.rabbitmq.com,users.rabbitmq.com,permissions.rabbitmq.com,queues.rabbitmq.com
kubectl --context Socrat -n rabbitmq get certificates,cronjobs,jobs
kubectl --context Socrat -n rabbitmq-system get deployments
```

## Onboarding

Add a unique entry under `tenants`, keeping both reserved probes. The name is the vhost and user; choose it once. Target an existing namespace and a workload with exactly the specified `app` label. Review ownership of the namespace, labels and Secret name before merging. An immutable owner ConfigMap at sync wave -2 rejects changing the target namespace or tier in place. Never bypass it with selective resource sync or force replacement. For handoff create a new tenant identity, quiesce the old consumer, drain under approval, revoke old broker access and close sessions, retire old delivery and namespace access, verify fresh authentication fails, then enable the successor. Retained old Secrets are not revocation.

```yaml
- name: invoices
  tier: critical
  namespace: billing
  app: invoice-worker
  connections: 20
  queues: 4
```

The controller generates credentials. A dedicated service account can patch only the precreated `socrat-rabbitmq-invoices` Secret in `billing` every five minutes. It cannot list Secrets. Mount it read-only; require the keys `RABBITMQ_HOST`, `RABBITMQ_PORT`, `RABBITMQ_USERNAME`, `RABBITMQ_PASSWORD`, `RABBITMQ_VHOST`, `RABBITMQ_URL` and `ca.crt`. Wait for delivery before starting clients. Never log the URI. Use the CA file and verify the full service hostname on AMQPS 5671. This is server-authenticated TLS with per-tenant username/password authentication, not mandatory client mTLS. `tls.caSecretName` supplies trust for operator HTTPS checks; `ssl_options.fail_if_no_peer_cert = false` lets password clients connect without presenting a certificate. Neither setting permits plaintext or bypasses vhost authorization. The delivery job owns `ca.crt` and the documented `RABBITMQ_*` keys only; the merge patch preserves other keys. Never adopt an existing foreign Secret. `RABBITMQ_CA_SHA256` identifies the exact PEM bytes delivered with the client credentials. On marker change, re-read `ca.crt` from the directory mount (not `subPath`), rebuild TLS contexts and reconnect pools; file projection alone does not refresh long-lived connections. Clients using environment variables must restart after controlled rotation. Routine CA renewal preserves the signing key (`rotationPolicy: Never`). Key replacement requires separate maintenance approval. Before changing the issuer, set `overlapCAs` in the catalog to the reviewed old **and** new public PEM roots, never private keys. Reconcile and wait for every delivery job and mounted Secret to carry both fingerprints. Restart the topology controller and reload all consumers including Traefik. Do not patch destination Secrets: delivery reconciles them. Replace the issuer only after trust acceptance, explicitly reissue every leaf, verify each live chain and new connection, then clear the overlap after all old leaves have retired and repeat the reload checks. Keep both anchors through rollback.

Publish persistent messages to direct exchange `events`, routing key `work`, with `mandatory`, confirms and handling of returns, nacks and uncertain outcomes. Consume `work` with bounded prefetch and manual ack after committing effects. Runtime clients cannot declare resources, publish directly to the separate `failures` exchange, or consume `dead`. Only `work` is bound to the client-writable exchange. Use stable IDs and an idempotency ledger; write a transactional outbox with the application transaction. Retry transient errors with bounded backoff (at most five application attempts), then reject without requeue. Common has no broker delivery counter. Critical adds a quorum delivery limit and at-least-once dead lettering. Each queue rejects publishes above 256 MiB ready bytes. A full DLQ can stall work; investigate before any replay. No global expiry or exactly-once promise.

## Official management consoles

Both consoles are planned for Internet access with native Authentik OIDC, without a VPN. Routes remain disabled by default. Review DNS, certificate issuance and an encrypted IAM backup first. Set `ui: true` and `publicUI: true` together per approved tier, leaving `privateCIDRs` empty. The private alternative requires explicit `privateCIDRs` and no `publicUI` flag. Never silently turn a private deployment public.

The public route serves only GET requests for the login shell, assets, callbacks and authentication discovery without credentials. Traefik removes Authorization on that route. Management API requests require a Bearer JWT and exclude the password login endpoint. The header matcher is not token validation: RabbitMQ validates the token and enforces the tier audience and permissions. Internal operators and observers retain their existing private API authentication. Verify that unauthenticated and Basic requests cannot read `/api/overview`, the password login endpoint is unreachable, and a valid human OIDC session can load queues. Never send real broker passwords through the public route.

The `letsencrypt-http01` ClusterIssuer uses a temporary cert-manager solver Ingress with class `traefik` on the HTTP entrypoint. Verify the challenge path reaches that solver and the UI Certificate is Ready; do not expose management over HTTP or add a permanent web route. The route uses verified HTTPS to management port 15671. Do not rely on an ingress login as broker authorization.

The platform emits `identity/authentik-rabbitmq-<tier>`. Add only the reviewed ConfigMap name to `blueprints.configMaps` in `deploy/platform/authentik/values.yaml` after creation. Inspect existing group ownership before applying. The public authorization-code client uses a per-tier issuer and exact callbacks. Confirm PKCE, MFA, discovery/JWKS trust, token audience and `rabbit_roles` in a human test without capturing tokens. Grant memberships separately. Administrators control the tier, monitors inspect statistics, developer groups are limited to their own vhost and diagnostic read pattern, not production consumption. No `diagnostic-*` queue is provisioned by default. This is a reserved permission pattern for separately approved diagnostic queues, not a way to peek at `work` or `dead`: RabbitMQ read permission would allow consuming messages. Verify wrong-tier tokens and users without groups fail from an external client. Keep UI disabled until acceptance; do not expose management directly. Hostnames: `rabbitmq.common.socrat.alchemmist.xyz` and `rabbitmq.critical.socrat.alchemmist.xyz`.

`stageIdentity: true` renders only the additional Authentik blueprint ConfigMap for an active tier with `ui: false`. Common stages this first. It does not import the blueprint, change broker authentication or open a route. The authoritative DNS renderer reserves both names at HOME, like the database consoles. Apply only through the commissioned authority workflow, verify both names on each authority and check the Internet client path before enabling a route. DNS alone grants no access. Keep Critical inactive until its broker gate passes.

## Observation and incidents

The observer uses a monitoring-only account over HTTPS for node alarms and queue statistics. Its separate synthetic user publishes a nonce every ~30 seconds, waits for confirmation, retrieves and acknowledges only probe work. Each tier has a dedicated `probe-<tier>` vhost and its own `work` queue, never a business queue. Stale or mismatched deliveries fail the sample and are rejected to the probe DLQ rather than acknowledged. The init container needs the hash-pinned Pika wheel via PyPI. The existing OTel receiver scrapes the observer on 9108. Grafana: RabbitMQ Overview, Applications and Queues. Confirm samples in Thanos and routing in Alertmanager. Missing management data is unknown, not zero. The same tier switch enables the cert-manager scrape on port 9402, filtered to RabbitMQ Certificate resources. Check CA, broker and enabled UI expiration series separately. Missing telemetry is a warning, not proof of validity; expiry alerts start below 14 days.

For availability alarms compare controller readiness, DNS, cert validity, Secret delivery, node alarms, queue membership and network paths. For disk or memory alarms throttle publishers and investigate consumers before adding capacity. For backlog, redelivery or dead letters, check downstream health and idempotency before any authorized replay. Treat observer failure separately from broker failure. Never purge queues, force boot, reset members or silence alerts as a diagnostic step.

## Acceptance, recovery and rollback

In an isolated rehearsal, verify invalid CA/hostname rejection, denied cross-tenant access, confirmed mandatory delivery, failed routing, bounded retries, DLQ and overflow. With separate authorization test single-member failure under load, reconnect, majority loss and recovery, checking confirmed IDs against a durable producer ledger. Verify no lost confirmed critical messages and tolerate duplicate delivery. Record results per tier; do not infer failover from pod readiness.

Git recovers topology, not messages. Keep encrypted off-cluster definitions and identity material under restricted custody; definitions may contain password hashes. For data recovery use an approved consistent offline backup preserving original node identities, versions and all data directories, or rebuild from an independent application outbox. Rehearse restore on an isolated network with publishers stopped, validate memberships and IDs, then reconcile consumers before cutover. No recurring independent backup or verified restore exists here.

Rollback by stopping new producers, draining with owner approval, reverting the client configuration and reconciling only affected applications. Keep the operators, trust and retained data intact. Reverting catalog entries alone does not revoke access with pruning disabled; review and revoke permissions, credentials, policy and any orphaned bindings explicitly. Never downgrade broker data directories across unsupported versions.
