# Kubernetes Ingress backend inventory

Read-only Socrat snapshot, 2026-12-11 20:32 UTC. Sources: `networking.k8s.io/v1` Ingress, Service and `discovery.k8s.io/v1` EndpointSlice across namespaces. 60 Ingress objects supplied 125 backend references, grouped into 57 distinct namespace/Service/port destinations. Repeated paths or hosts count as references, not independent clients. No hostnames, request paths or user traffic needed for this check.

| Namespace | Referring Ingress objects | Service:declared port | References | Distinct explicitly ready addresses | Object check |
| --- | --- | --- | ---: | ---: | --- |
| argocd | argo-cd-argocd-server | `argo-cd-argocd-server:443` | 1 | 1 | ready |
| automation | n8n, n8n-machine-endpoints | `n8n:80` | 10 | 2 | ready |
| automation | spi-queue-ui | `spi-queue-ui:8080` | 1 | 1 | ready |
| blog | blog | `blog:80` | 2 | 2 | ready |
| blog | entrance-blog-apex-challenge | `entrance-blog-apex-challenge:8080` | 1 | 1 | ready |
| blog | entrance-blog-www-challenge | `entrance-blog-www-challenge:8080` | 1 | 1 | ready |
| cats | cats | `cats:80` | 1 | 2 | ready |
| cattle-monitoring-system | public-web-grafana-mcp | `grafana-mcp:8000` | 1 | 1 | ready |
| cattle-system | public-web-rancher | `public-web-rancher-proxy:80` | 1 | 1 | ready |
| format-quorum | format-quorum | `format-quorum:80` | 1 | 1 | ready |
| harbor | harbor-ingress | `harbor-core:80` | 4 | 1 | ready |
| harbor | harbor-ingress | `harbor-portal:80` | 1 | 1 | ready |
| identity | authentik-server, rustfs-authentik-browser, socrat-password-self-service | `authentik-server:80` | 4 | 2 | ready |
| identity | authwall | `authwall:80` | 1 | 1 | ready |
| identity | netbird-http | `netbird-edge-forwarder:8080` | 5 | 1 | ready |
| identity | netbird-grpc | `netbird-edge-forwarder-grpc:8082` | 2 | 1 | ready |
| identity | netbird-relay-home | `netbird-relay-home:33080` | 1 | 1 | ready |
| identity | netbird-relay-vps | `netbird-relay-vps:33080` | 1 | 1 | ready |
| identity | openhands-oidc | `openhands-oidc:4180` | 1 | 1 | ready |
| identity | password-self-service | `password-self-service:80` | 6 | 1 | ready |
| identity | public-web-grafana | `public-web-grafana-proxy:80` | 1 | 1 | ready |
| identity | rustfs-console-browser | `rustfs-console-http:80` | 1 | 1 | ready |
| identity | rustfs-evidence-browser | `rustfs-gateway:8080` | 2 | 1 | ready |
| identity | rustfs-public-reader | `rustfs-public-reader:80` | 2 | 2 | ready |
| identity | socrat-authentik-theme | `socrat-authentik-theme:80` | 1 | 3 | ready |
| img-proxy | img-proxy | `img-proxy:80` | 1 | 1 | ready |
| kosm-test | hello-3a8c8dc0 | `hello-3a8c8dc0:80` | 1 | 1 | ready |
| kosm-test | kosm-public-api | `kosm-api:80` | 2 | 1 | ready |
| llm | litellm, litellm-alias-browser | `litellm:4000` | 2 | 1 | ready |
| llm | litellm-branding | `litellm-branding:8080` | 1 | 1 | ready |
| llm | open-webui, webui-alias-browser | `open-webui:8080` | 2 | 1 | ready |
| llm | search-browser | `searxng:8080` | 1 | 1 | ready |
| lms | lms | `lms:80` | 1 | 1 | ready |
| mariadb | phpmyadmin | `phpmyadmin:80` | 1 | 1 | ready |
| monori | entrance-monori-challenge | `entrance-monori-challenge:8080` | 1 | 1 | ready |
| monori | monori | `monori:80` | 1 | 1 | ready |
| postgres | pgadmin | `pgadmin:80` | 1 | 1 | ready |
| pr-agent | pr-agent | `pr-agent:80` | 1 | 1 | ready |
| redis | redisinsight | `redisinsight:4180` | 1 | 1 | ready |
| remark42 | remark42 | `remark42:80` | 1 | 1 | ready |
| rustfs | rustfs-public-files | `rustfs:9000` | 2 | 1 | ready |
| schoolbot | schoolbot | `schoolbot:80` | 1 | 1 | ready |
| socrat-bot | socrat-bot | `socrat-bot:8080` | 5 | 1 | ready |
| socrat-home | socrat-home | `socrat-home:8080` | 1 | 2 | ready |
| syncthing | syncthing-browser-oidc-browser | `syncthing-browser-oidc:80` | 1 | 1 | ready |
| tavrik | tavrik | `tavrik:80` | 1 | 1 | ready |
| traefik-edge | entrance-fleet-challenge | `entrance-fleet-challenge:8080` | 32 | 1 | ready |
| traefik-edge | traefik-edge-vpn | `traefik-edge-panel:18082` | 1 | 1 | ready |
| traefik-edge | traefik-edge-vpn | `traefik-edge-subscriptions:12096` | 1 | 1 | ready |
| traefik-edge | traefik-edge-vpn | `traefik-edge-subscriptions-json:12096` | 1 | 1 | ready |
| traefik-edge | traefik-edge-trojan-transit | `traefik-edge-trojan:32087` | 1 | 1 | ready |
| umami | umami | `umami:80` | 1 | 1 | ready |
| uptime-kuma | kuma-admin-browser, uptime-kuma | `public-web-kuma-proxy:80` | 2 | 2 | ready |
| venice-api | venice-api | `venice-api:8080` | 1 | 1 | ready |
| wiki | wiki-runtime-wiki | `wiki-runtime-wiki:http` | 1 | 1 | ready |
| wishlist | wishlist | `wishlist:80` | 1 | 1 | ready |
| wishlist-beta | wishlist-pr-3-6b9cac1a | `wishlist-pr-3-6b9cac1a:80` | 1 | 1 | ready |

Ingress service references are stable identities resolved by the controller. Numeric addresses in the associated slices need not be application configuration. Port matching uses the declared Service port (number or name), then the Service port name and protocol in EndpointSlice. Only `ready: true` is counted; missing conditions do not establish failure. This does not test ingress class selection, HTTP routing, TLS, Host headers, NetworkPolicy or authentication. No request or change was made. Traefik custom resources and other gateways are outside this table.

## Traefik custom route backends (December 11 follow-up)

Separate live denominator: two HTTP `IngressRoute`, seven `IngressRouteTCP` and three `IngressRouteUDP` objects. Each declared one backend. Eleven references point to namespace-local Kubernetes Services (ten distinct namespace/Service/port/protocol destinations); the other is a built-in controller action. No standalone `TraefikService` objects were returned. Named port and protocol were checked against both Service and EndpointSlice. Counts below are explicitly ready Pod endpoints, not successful client transactions.

| Route namespace | Route | Transport | Service port → endpoint port | Ready pods |
| --- | --- | --- | --- | ---: |
| automation | n8n-deny-password-login | HTTP rule | `noop@internal` (Traefik internal) | n/a |
| vpn-transit | moscow-ingress-canary | HTTP | `moscow-ingress-canary:80` → 18081 | 1 |
| kube-system | home-web-fallback | TCP/TLS passthrough | `home-legacy-web:443` → 8443 | 2 |
| public-entry-private | home-kosm-sandbox | TCP/TLS passthrough | `local-entrance:443` → 443 | 4 |
| public-entry-private | home-local-web | TCP/TLS passthrough | `local-entrance:443` → 443 | 4 |
| vpn-transit | moscow-tcp-32053 | TCP | `vpn-transit:tcp-32053` → 32053 | 1 |
| vpn-transit | moscow-tcp-32083 | TCP | `vpn-transit:tcp-32083` → 32083 | 1 |
| vpn-transit | moscow-tcp-32084 | TCP | `vpn-transit:tcp-32084` → 32084 | 1 |
| vpn-transit | moscow-tcp-443 | TCP/TLS passthrough | `vpn-transit:tcp-443` → 443 | 1 |
| vpn-transit | moscow-udp-32085 | UDP | `vpn-transit:udp-32085` → 32085 | 1 |
| vpn-transit | moscow-udp-32086 | UDP | `vpn-transit:udp-32086` → 32086 | 1 |
| vpn-transit | moscow-udp-443 | UDP | `vpn-transit:udp-443` → 443 | 1 |

`noop@internal` in `charts/n8n/templates/password-login-deny.yaml` is intentional for the matching password-login POST rule; it must not resolve via DNS. The two references to `local-entrance` share a Service, and TCP/443 and UDP/443 on `vpn-transit` are separate transports. No password attempt, canary traffic, tunnel probe, packet forwarding or route change was performed. No missing Service, port or ready target was found; do not infer working public ingress or VPN from this object inventory.

### Middleware and upstream TLS are separate dependencies

At this snapshot the three native Ingress middleware annotations referenced existing Traefik Middleware objects: RustFS browser forward-auth, the password self-service redirect and the transit IP allowlist. Only forward-auth declares an outbound URL; neither a redirect nor an allowlist is a backend service call.

| Consumer | Transport / identity | Observation and decision |
| --- | --- | --- |
| Traefik on behalf of `identity/rustfs-console-browser` | `argocd/rustfs-browser-auth` → `https://rustfs.socrat.alchemmist.xyz/outpost.goauthentik.io/auth/traefik` | The running Traefik pod resolved the authority to a public IPv4 address. A candidate for internal transport investigation, not a direct swap to the RustFS object or console Service: this is an Authentik outpost route. Preserve Host, SNI, forward-auth headers and denial behavior; no authenticated request or session was tested. Source: `charts/rustfs/templates/browser-routes.yaml`. |
| Traefik → `argocd/argo-cd-argocd-server` | Service annotation selects HTTPS and `argocd/argocd-verified-tls`; TLS server name is `argocd.socrat.alchemmist.xyz`, verification not disabled | Service discovery and the public certificate identity intentionally differ. Do not rewrite SNI to a `.svc` name. Source: `deploy/argocd/server-transport.yaml`, `deploy/platform/argo-cd/values.yaml`. Object checks do not prove an authenticated Argo operation. |

No routing, TLS, IP allowlist or authentication setting was changed.

**RustFS forward-auth negative-path comparison.** Connected via `nc` in a running Traefik pod (pod DNS and TCP), using a verifying TLS client on the operator side of that byte stream and the pod image's CA bundle. Selected public destination → `traefik.kube-system.svc.cluster.local:443` → public destination, retaining `rustfs.socrat.alchemmist.xyz` as SNI and HTTP Host throughout. A single unauthenticated GET of `/outpost.goauthentik.io/auth/traefik` per connection, with the original HTTPS host and `/` as forwarded URI, yielded verified TLS 1.3 and HTTP 302 to the Authentik hostname each time. Redirects were not followed; no cookies, credentials, response bodies or redirect parameters retained. The more-specific `/outpost.goauthentik.io/` Ingress routes directly to `authentik-server:80` without the console middleware, avoiding recursion for that path. This tests a candidate destination and unauthenticated response, not the middleware's own TLS client or authorized session handling. Do not change the forward-auth URL to the Traefik service name: that changes authority. No resolver or middleware changed and no rollback was needed.
