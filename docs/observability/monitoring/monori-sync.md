# Monori bank sync

Use Grafana dashboard `monori-bank-sync`. The first rollout needs only existing
namespace logging. Filter Loki with `{k8s_namespace_name="monori"} |= "bank_sync "`
and follow one random `trace_id` from launch to failure or browser completion.
The ID is not a user, connection or public run identifier. `connection_busy` is
an API refusal before launching a second browser. A completed browser trace is
not a ledger commit or evidence that the bank returned the entire period.

## Commissioning Tempo

1. Release the instrumented worker first. Do not enable screenshots, export page
   content, retrieve credentials, or launch real bank operations to test telemetry.
2. With platform approval, provision the dedicated `otel-app-tls-monori` client
   leaf and mirror through the existing `ansible/playbooks/otel-application-credentials.yml`
   process. Review the shared playbook scope before running it. Provision the
   source and target before updating the mirror. Named leaf renewal can restart
   `monori-sync`; choose an idle maintenance window. No CA key is distributed.
3. Check issuance, mirror success and target presence by metadata only. In a
   reviewed GitOps change enable `observability.traces` in `deploy/monori/values.yaml`.
   Never substitute another application's credentials. The worker alone uses
   OTLP/HTTP over verified mTLS to the existing application ingress.
4. Check `monori` readiness and the next owner-initiated run. Match the Loki
   ID in Tempo, service `monori-sync`, span `bank.sync`. Spans are batched at
   browser exit and subject to existing sampling. A parked worker may not yet
   have exported a trace. Record evidence without sensitive payloads.

Rollback: set `observability.traces: false` through GitOps. Logs and the dashboard
remain usable. Disable `observability.dashboard` independently if necessary.
