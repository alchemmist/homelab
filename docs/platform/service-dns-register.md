# Service DNS dependency register (partial)

Read-only sample on 2026-12-11 UTC, context `Socrat`, source revision `ee6224442`. The live Deployment pod templates below specify `OTEL_EXPORTER_OTLP_ENDPOINT` as HTTPS to `otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318`. Preserve its TLS hostname and existing client identity. No address change or rollback was applied.

| Pod consumer (llm namespace) | Configuration source | Status and remaining acceptance check |
| --- | --- | --- |
| Deployment/litellm | `deploy/platform/litellm/values.yaml` | DNS configured; correlate a natural SDK export with collector intake and storage |
| Deployment/open-webui | `deploy/monitoring/otel-open-webui-sdk-values.yaml` | DNS configured; correlate a natural SDK export with collector intake and storage |
| Deployment/vllm | `deploy/monitoring/otel-vllm-sdk-values.yaml` | DNS configured; correlate a natural SDK export with collector intake and storage; do not generate paid traffic |

Service port and `EndpointSlice/otel-application-ingress-host` exist in `cattle-monitoring-system`. Neither object proves delivery. Literal IPv4 URL hosts in Deployment, StatefulSet and DaemonSet env values in this pass were loopback or wildcard (including proxy endpoints and a listener), not confirmed remote cutover candidates. This excludes indirect configuration, embedded addresses, workflow definitions, host units and public DNS detours. The IPv4 pattern matched 293 tracked files under ansible, services, scripts and ci, not 293 dependencies.

| Separate path | Source | Status / next gate |
| --- | --- | --- |
| Operators and K3s agents → private API | [HA plan](../plans/private-kubernetes-api-ha.md) | Unknown live publication state; reattest backends, listeners and resolvers separately before client changes. No rollback exercised. |
