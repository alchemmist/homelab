# Remote Kosm MCP

The public resource is `https://mcp.kosm.socrat.alchemmist.xyz/mcp`.
Developers add this URL in their MCP client and sign in through Authentik.
The existing Kosm developer group and API authorization apply.

## Verify activation

The active overlay pins the Kosm platform images and runs one MCP replica.
Cert-manager provisions distinct broker and resource signing keys in
`kosm-test`. Certificate renewals retain the existing keys. The init container
extracts the resource public key for the broker. The broker and MCP each mount
only their own private key. Restrict Secret access to trusted Kosm operators.

1. Confirm both key certificates and the MCP Deployment are ready, the
   Authentik blueprint registered the exact callback, and the public wildcard
   certificate covers the endpoint. Keep the SQLite session volume private.
2. Confirm OAuth discovery returns metadata and an unauthenticated MCP call
   receives HTTP 401.
3. Add the MCP URL to a clean Codex profile, sign in, and call
   `list_services`. Verify a log snapshot, deploy and rollback on a
   disposable service. Confirm an account outside the developer group
   cannot call Kosm.

Keep the CLI OAuth callback registered alongside the MCP callback. The MCP
container has no Kubernetes API credentials. Disabling the deployment stops
MCP and the broker while preserving the persistent session volume.
