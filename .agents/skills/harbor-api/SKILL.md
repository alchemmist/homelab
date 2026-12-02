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
