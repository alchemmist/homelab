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

## When the user already supplied a robot secret

Treat a bare token following the access prompt as the credential for the named project. Do not restart onboarding, ask for a JSON export, ask for the robot username, or make rotation a prerequisite just because the user pasted it. Save it privately and continue the original request in the same turn. Never repeat the value in a reply or tool argument.

Use `scripts/accept-robot.py PROJECT` (relative to this skill) with the supplied secret on private stdin. On a local Mac, **if the user has identified the clipboard as containing the robot secret**, pipe `pbpaste` directly to the helper; do not inspect or print the clipboard. If private stdin is unavailable, ask only “Скопируй секрет робота в буфер и напиши «готово»”; no file, shell command or new robot is needed. Use this clipboard route only on the user's behalf, not for tokens quoted as examples in a transcript. Then use the installed credential for the requested API read. For project usage, query `GET /projects/{project}/summary` and report `quota.used.storage` in GiB, not the configured limit.

## Obtain access (one-time operator handoff)

Use the project named in the task, not a hard-coded `homelab`. For example, if the task is about `schoolbot`, the entire user-facing instruction is: **Open Projects → schoolbot → Robot Accounts → New Robot Account. Name it `agent`, select the permissions you want, and create it. Download the robot JSON and tell me “ready”.** If the client provides private secret input, supplying just the secret there is enough instead. Do not give the user shell commands or ask them to build a credential file.

Agent responsibilities:

- Derive the login as literal `robot$<project>+agent`; for `schoolbot` it is `robot$schoolbot+agent`. Do not ask the user to confirm it. In shell use `printf 'robot$%s+agent' "$project"` so `$` stays literal. The name does not constrain permissions; Select all means every listed permission in that project.
- If a secret has already been supplied for this task, do not echo it or ask for it again. Use a private credential-input channel where available; do not interpolate secrets into logged tool calls. For a local downloaded export, find the matching Harbor robot JSON in Downloads by checking its `name` privately; never print the JSON. If the runtime cannot access Downloads, request only a private attachment or mounted file, not manual installation commands.
- Manage storage yourself: under the runtime user's `~/.config/homelab/harbor/<project>/` (0700), privately install the matching JSON as `agent.json` (0600). For secret-only input store the derived `name` and supplied `secret` in that format. Never put credentials in the checkout. For a pod use an operator-mounted read-only Secret instead. Do not borrow the CI or Kubernetes robots.
- Verify with a non-mutating request in the requested project matching the chosen permissions, then report only the result. Do not assume repository list or quota read was granted. Do not perform a write just to test access.

### Agent: use the handed-off credential

Use `agent.json` by default, or set `HARBOR_ROBOT_JSON` to the mounted file path. The following performs a real, non-mutating inventory check against the private project; it prints only the HTTP status. Keep subsequent REST requests in the same subshell before cleanup.

```bash
(
  set +x
  set -eu -o pipefail
  umask 077
  project=${HARBOR_PROJECT:?set to the project from the task}
  robot=${HARBOR_ROBOT_JSON:-$HOME/.config/homelab/harbor/$project/agent.json}
  test -r "$robot" || { echo 'Missing robot export: request operator handoff or mount' >&2; exit 1; }
  HARBOR_NETRC=$(mktemp)
  trap 'rm -f -- "$HARBOR_NETRC"' EXIT
  jq -er 'select((.name | type) == "string" and (.secret | type) == "string") |
    "machine harbor.socrat.alchemmist.xyz login \(.name) password \(.secret)"' "$robot" > "$HARBOR_NETRC"
  api=https://harbor.socrat.alchemmist.xyz/api/v2.0
  curl -fsS --netrc-file "$HARBOR_NETRC" -o /dev/null -w 'repository list: HTTP %{http_code}\n' \
    "$api/projects/$project/repositories?page_size=1"
  # Insert the authorized REST operation here; reuse --netrc-file "$HARBOR_NETRC".
)
```

Expect `200` if you granted repository list. Otherwise a `403` here can be intentional; do not broaden permissions just to pass this check. A public ping does not verify private access. On `401`, have the operator verify the full robot name, secret and expiry; on `403`, verify the specific permission and project. A successful read does not prove write access. Verify writes by reading back the requested change, not by making an unrelated test write.

## REST workflow

Start with a read of the exact target. For example, with `HARBOR_NETRC` pointing to the authorized netrc file:

```sh
api=https://harbor.socrat.alchemmist.xyz/api/v2.0
curl --silent --show-error --fail --netrc-file "${HARBOR_NETRC:?}" "$api/projects/$project" | jq '{name, project_id}'
```

Paths below are relative to `$api`. Resolve the full repository name and immutable digest first; do not assume a mutable tag still points to the intended artifact.

| Task | Request | Verification |
| --- | --- | --- |
| Inspect artifact | `GET /projects/{project}/repositories/{repo}/artifacts/{digest}` | Confirm digest and current tags. |
| Start scan | `POST /projects/{project}/repositories/{repo}/artifacts/{digest}/scan` | Poll artifact metadata with `?with_scan_overview=true` at bounded intervals; acceptance is not completion. |
| Add tag | `POST /projects/{project}/repositories/{repo}/artifacts/{digest}/tags` with JSON `{"name":"release-tag"}` | Read the artifact by the new tag and compare its digest. |

Before a write, confirm the requested project, digest and effect. On timeout or conflict, read back state before retrying. On 401/403 check identity, expiry and scope; do not escalate or rotate automatically. Deletion, retention changes and project administration require explicit scope; never use a production write just to test access.
