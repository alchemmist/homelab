# Monori PR previews

The protected Kosm controller targets `monori-beta` only. Each eligible same-repository PR gets its own database on `pg-internal`, retains it across updates and for 72 hours after merge, and requests immediate cleanup on unmerged closure. Only the API and bundled frontend run. Workload egress permits cluster DNS and PostgreSQL, not bank endpoints.

The reconciler runs every ten minutes. The main-only `socrat-beta` Actions environment holds the dedicated Harbor writer. The namespace uses a separate pull-only robot via `beta-harbor-pull`. Rotate both robots before expiry.

Provision `beta-github-pulls-read` in `monori-beta` through the operator secret channel, with key `token` scoped to `alchemmist/monori` and Pull requests: read. Only the reconciler mounts it. Without it, GitHub requests use the shared anonymous quota. Do not copy a personal CLI session or publisher credential.
