---
name: harbor-api
description: Use for Harbor project, artifact, tag, scan, and image operations in Socrat without browser automation.
---

# Operate Harbor through its APIs

Read the [Harbor runbook](../../../docs/platform/harbor/harbor.md) for registry policy, robot scopes and credential handling. Use `https://harbor.socrat.alchemmist.xyz` with certificate verification enabled. No MCP server is required.

## Choose the interface and identity

- Use Harbor REST `/api/v2.0` for metadata and management. Consult the instance's [API explorer](https://harbor.socrat.alchemmist.xyz/devcenter-api-2.0) for paths, schemas, pagination and repository-name escaping; the explorer is documentation, not a required UI step.
- Use an OCI client (`oras`, `crane`, or `docker`) for image push/pull via Registry `/v2/`. Use an isolated credential store and password-stdin when logging in.
- Authenticate REST calls with HTTPS Basic authentication using an explicitly provisioned robot name and secret. Scope the robot to the project and actions requested. Do not borrow `ci-push`, `cluster-pull` or an admin password. If access is missing, request it; on this instance project creation is admin-only.
- Supply credentials privately, e.g. a host-specific netrc mounted outside Git (mode `0600`). Never print the file, pass secrets in command arguments or enable shell tracing or HTTP debug logs.

## Obtain access (one-time operator handoff)

The repository does not contain a login. Provision the identity for the **agent runtime**, not just the operator’s shell:

1. A project administrator signs in to Harbor, opens **Projects → homelab → Robot Accounts → New Robot Account** and creates `agent-read` with an expiry and project-scoped permissions. For inventory grant repository list and artifact read/list; add tag list or repository pull only if needed. Export the generated robot JSON at creation. Use its full `name` (including prefix), not the display name.
2. For an approved write task, create a **separate** `agent-write` project robot. Include the read permissions needed for verification, then grant only the target action: tag create for REST tagging, scan create for scanning, or repository pull **and** push for an OCI upload. Do not grant delete, project admin or system-wide access. Keep the write credential out of read-only sessions.
3. For a local agent, privately install the export as `~/.config/homelab/harbor/agent-read.json` (or `agent-write.json`) **under the agent’s OS account**, directory `0700`, file `0600`. For a pod, have its operator mount only the selected credential as a read-only Secret file accessible to its runtime UID. Pass the file **path**, never its contents, to the agent. An agent in a container cannot use a path on the Mac unless explicitly mounted. The existing Mac `cluster-pull.json` and `ci-push.json` belong to Kubernetes and CI; they are not pre-provisioned REST agent credentials.

### Agent: use the handed-off credential

In a Bash subshell, use the read file by default (for an authorized write session, set `HARBOR_ROBOT_JSON` to the separate write export). The following performs a real, non-mutating inventory check against the private project; it prints only the HTTP status. Keep subsequent REST requests in the same subshell before cleanup.

```bash
(
  set +x
  set -eu -o pipefail
  umask 077
  robot=${HARBOR_ROBOT_JSON:-$HOME/.config/homelab/harbor/agent-read.json}
  test -r "$robot" || { echo 'Missing robot export: request operator handoff or mount' >&2; exit 1; }
  HARBOR_NETRC=$(mktemp)
  trap 'rm -f -- "$HARBOR_NETRC"' EXIT
  jq -er 'select((.name | type) == "string" and (.secret | type) == "string") |
    "machine harbor.socrat.alchemmist.xyz login \(.name) password \(.secret)"' "$robot" > "$HARBOR_NETRC"
  api=https://harbor.socrat.alchemmist.xyz/api/v2.0
  curl -fsS --netrc-file "$HARBOR_NETRC" -o /dev/null -w 'repository list: HTTP %{http_code}\n' \
    "$api/projects/homelab/repositories?page_size=1"
  # Insert the authorized REST operation here; reuse --netrc-file "$HARBOR_NETRC".
)
```

Expect `200`. A public ping does not verify private access. On `401`, have the operator verify the full robot name, secret and expiry; on `403`, verify the specific permission and project. A successful read does not prove write access. Verify writes by reading back the requested change, not by making an unrelated test write.

## REST workflow

Start with a read of the exact target. For example, with `HARBOR_NETRC` pointing to the authorized netrc file:

```sh
api=https://harbor.socrat.alchemmist.xyz/api/v2.0
curl --silent --show-error --fail --netrc-file "${HARBOR_NETRC:?}" "$api/projects/homelab" | jq '{name, project_id}'
```

Paths below are relative to `$api`. Resolve the full repository name and immutable digest first; do not assume a mutable tag still points to the intended artifact.

| Task | Request | Verification |
| --- | --- | --- |
| Inspect artifact | `GET /projects/{project}/repositories/{repo}/artifacts/{digest}` | Confirm digest and current tags. |
| Start scan | `POST /projects/{project}/repositories/{repo}/artifacts/{digest}/scan` | Poll artifact metadata with `?with_scan_overview=true` at bounded intervals; acceptance is not completion. |
| Add tag | `POST /projects/{project}/repositories/{repo}/artifacts/{digest}/tags` with JSON `{"name":"release-tag"}` | Read the artifact by the new tag and compare its digest. |

Before a write, confirm the requested project, digest and effect. On timeout or conflict, read back state before retrying. On 401/403 check identity, expiry and scope; do not escalate or rotate automatically. Deletion, retention changes and project administration require explicit scope; never use a production write just to test access.
