# Upstream provenance

Vendored from OpenHands/OpenHands tag v1.43.0, helm/agent-canvas.
Runtime image and appVersion: https://github.com/OpenHands/OpenHands/releases/tag/v1.60.0
The chart retains local safety, backup and SDK iteration overlay changes.
Before rollout, back up the automation database and verify Alembic revision 054.
Startup migrations are disabled for PostgreSQL.
Overrides: deploy/openhands/values.yaml. Official public GHCR image, immutable digest;
no custom UI, host Docker socket, host paths, Kubernetes RBAC or serviceaccount token.
Canvas/Agent Server/automation execute inside a dedicated non-root container, not
on the node host. Single owner, shared container across conversations; this is not
per-conversation container isolation or a multi-user security boundary.
