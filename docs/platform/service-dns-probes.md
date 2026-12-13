# Blackbox exporter dependency sample

**Historical snapshot.** The later NFS and `syncthing-0` scheduled targets now use Service DNS; see the [current rollout register](service-dns-register.md).

Socrat snapshot: 2026-12-11 19:37 UTC. Consumer: monitoring-service-probes pods. Configuration: `charts/monitoring-k3s/values.yaml` and the live `cattle-monitoring-system/monitoring-service-probes` ServiceMonitor. Values below are observed Prometheus `probe_success` samples grouped by service_id (not application transactions). HTTP paths omitted. No scheduled probes changed.

| ID | Target authority | Module | Address role | Sample values |
| --- | --- | --- | --- | --- |
| blog | blog.blog.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| cats | cats.cats.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| format-quorum | format-quorum.format-quorum.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| image-proxy | img-proxy.img-proxy.svc.cluster.local:80 | tcp_connect | Service DNS | 1, 1 |
| lms | lms.alchemmist.xyz:443 | http_3xx | public redirect probe | 1, 1 |
| monori | monori.monori.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| monori-api | back.monori.svc.cluster.local:8000 | http_2xx | Service DNS | 1, 1 |
| monori-sync | monori-sync.monori.svc.cluster.local:8010 | http_2xx | Service DNS | 1, 1 |
| remark42 | remark42.remark42.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| socrat-home | socrat-home.socrat-home.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| umami | umami.umami.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| status | gatus.uptime-kuma.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| wiki | wiki-runtime-wiki.wiki.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| litellm | litellm.llm.svc.cluster.local:4000 | http_2xx | Service DNS | 1, 1 |
| open-terminal | open-terminal.llm.svc.cluster.local:8000 | http_2xx | Service DNS | 1, 1 |
| open-webui | open-webui.llm.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| searxng | searxng.llm.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| vllm | vllm.llm.svc.cluster.local:8000 | http_2xx | Service DNS | 1, 1 |
| rancher | rancher.cattle-system.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| grafana | kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| prometheus | kube-prometheus-stack-prometheus.cattle-monitoring-system.svc.cluster.local:9090 | http_2xx | Service DNS | 1, 1 |
| alertmanager | kube-prometheus-stack-alertmanager.cattle-monitoring-system.svc.cluster.local:9093 | http_2xx | Service DNS | 1, 1 |
| grafana-mcp | monitoring-grafana-mcp-health.cattle-monitoring-system.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| edge-home | 109.173.40.247:443 | tcp_connect | specific entrance TCP check | 1, 1 |
| edge-vps | 109.120.141.60:443 | tcp_connect | specific entrance TCP check | 1, 1 |
| vpn | traefik-edge-trojan.traefik-edge.svc.cluster.local:32087 | tcp_connect | Service DNS | 1, 1 |
| x-ui | x-ui.x-ui.svc.cluster.local:2053 | tcp_connect | Service DNS | 1, 1 |
| litellm-db | pg-common-rw.postgres.svc.cluster.local:5432 | tcp_connect | Service DNS | 1, 1 |
| umami-db | pg-common-rw.postgres.svc.cluster.local:5432 | tcp_connect | Service DNS | 1, 1 |
| litellm-branding | litellm-branding.llm.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| syncthing-0 | 10.250.0.1:18444 | http_2xx | fixed host | 1, 1 |
| nfs | 192.168.0.23:2049 | tcp_connect | fixed host | 1, 1 |
| n8n | n8n.automation.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| authentik | authentik-server.identity.svc.cluster.local:80 | http_2xx | Service DNS | 0, 1 |
| harbor | harbor-core.harbor.svc.cluster.local:80 | http_2xx | Service DNS | 1, 1 |
| argocd | argo-cd-argocd-server.argocd.svc.cluster.local:80 | http_3xx | Service DNS | 1, 1 |
| socrat-bot | socrat-bot.socrat-bot.svc.cluster.local:8080 | http_2xx | Service DNS | 1, 1 |
| edge-moscow | 91.189.82.238:443 | tcp_connect | specific entrance TCP check | 1, 1 |
