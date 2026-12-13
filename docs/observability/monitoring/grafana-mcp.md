# Grafana MCP

User connection instructions live in `wiki/content/observability/grafana-mcp.md` and are published at <https://wiki.socrat.alchemmist.xyz/observability/grafana-mcp/>.

The Streamable HTTP endpoint is `https://grafana-mcp.socrat.alchemmist.xyz/mcp`. The existing reviewed public exact `/mcp` bearer-auth route and private gateway are supported; VPN-only descriptions predate that public-entry migration. Authentication uses a dedicated bearer token stored in `cattle-monitoring-system/grafana-mcp-credentials`, key `client-token`. Never publish the token or reuse the Grafana administrator password as an MCP credential.

The MCP service reads Grafana through its Kubernetes Service. Keep the server read-only and its Grafana identity at Viewer permissions; declarative dashboard and alert changes belong in homelab. Do not broaden the reviewed route to the whole server or disable bearer/Host/TLS checks. Project agent setup and telemetry tools: [official-mcp.md](../../platform/agent-access/official-mcp.md).

## Deployment

The official `grafana/mcp-grafana:2.0.2` image is pinned by digest in `charts/grafana-mcp/values.yaml`. Ansible creates or reuses the `socrat-mcp` Grafana service account with Viewer permissions, provisions independent Grafana and client tokens, and deploys the private gateway and DNS record.

The credential bootstrap runs on socrat-0. The role stages `controller_service.py`
next to `bootstrap_credentials.py`; keep them together. It requires `dig` and
checks the single Grafana Service DNS answer against Kubernetes and named
`http-web` TCP port 80 before reading the bootstrap input or MCP Secret.
No proxy, redirects or fallback to an unchecked address. This is separate
from the MCP server's in-cluster connection and the public client URL.

Run from `ansible/`:

```sh
ansible-playbook -i inventory/hosts.yml playbooks/grafana-mcp.yml --ask-become-pass
```

The first run also requires `grafana_mcp_admin_user` and `grafana_mcp_admin_password` through a protected extra-vars file or Ansible Vault. Existing credentials are reused on subsequent runs without the administrator password. Sensitive bootstrap tasks use `no_log`; no token belongs in inventory. Secret resource-version changes trigger a deployment rollout when this playbook is reapplied, so environment-based credentials pick up rotations.

The MCP Service remains ClusterIP-only behind the reviewed HTTPS ingress and private gateway. Its private nginx virtual host preserves the client Authorization header and supports streaming without buffering. The endpoint shares Grafana's node placement on socrat-1 and is not independently highly available. Public HTTP-01 routes exist temporarily only for certificate validation.

## Acceptance

Run `python3 scripts/check-grafana-mcp.py` from the repository root. It reads the client token through SSH without printing it.

For a client with a stale DNS cache, `--address 10.250.0.3` overrides resolution only inside the checker and keeps hostname/certificate verification intact. This proves private HTTPS connectivity but does not prove the client's system DNS cache is current.

Verify trusted HTTPS over WG, rejection without a token and with an incorrect token, successful MCP initialization and `tools/list`, and a real dashboard read and Prometheus query. Confirm write tools are absent. Check that only the reviewed `/mcp` bearer-auth route is exposed; missing/invalid credentials must be rejected. A browser GET of `/mcp` is not a protocol health check.

## Wiki publication

The deployed wiki uses the shared `hugo-docs` runtime. Accepted local publications and its persistent data are authoritative; Git is synchronized in the background. Follow `docs/applications/wiki/README.md` and inspect the live page after publishing. Do not overwrite `/data/repository`, force-reset it to GitHub, or restart the wiki to bypass pending publications. A committed Markdown file alone is not proof that the live page has been published.

The normal synchronization worker fetches the remote branch approximately every 30 seconds. After processing its pending local publications without conflicts, it imports the content prefix, validates and renders it, and atomically publishes the resulting snapshot. Push the new page through the normal Git workflow, then verify the live URL. If publication is delayed, inspect the runtime synchronization status and logs rather than bypassing the worker.
