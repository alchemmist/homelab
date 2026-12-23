# Remote Kosm MCP

The public resource is `https://mcp.kosm.socrat.alchemmist.xyz/mcp`.
Developers add this URL in their MCP client and sign in through Authentik.
The existing Kosm developer group and API authorization apply.

## Activate

1. Confirm the Git-build schema is installed, both Kosm platform images
   have been promoted and no Kosm service uses the reserved name `mcp`.
   Confirm the public wildcard certificate and route cover the endpoint.
2. Provision two independent RSA keys through the secret manager. Put the
   broker's signing key in `kosm-test/kosm-mcp-oauth` under
   `signing-key.pem` and the resource's private key in
   `kosm-test/kosm-mcp-resource` under `private-key.pem`. Ensure only
   trusted Kosm operators can read these Secrets.
3. Put `resource-clients.json` in the broker's Secret. It is an array
   with a client whose `client_id` is `kosm-mcp`, `name` is `Kosm MCP`,
   `resource` is the MCP endpoint URL and `public_key_pem` holds the
   public key matching the resource's private key.
4. Verify the Authentik blueprint registered the exact callback, the
   OAuth volume is writable by UID 65532 and limited to the broker, and
   the MCP image points to the published digest. Review storage protection
   for the SQLite volume, which holds upstream OAuth sessions. Set the
   MCP Deployment to one replica in Git after the prerequisites pass.
5. From a clean Codex profile add the MCP URL and complete OAuth login.
   Verify `list_services`, a bounded log snapshot, deploy and rollback
   on a disposable service. Confirm missing and invalid tokens receive
   HTTP 401 and an account outside the developer group cannot call Kosm.

Keep the CLI OAuth callback registered alongside the MCP callback. The MCP
container has no Kubernetes API credentials. Disabling the deployment stops
MCP and the broker while preserving the persistent session volume.
