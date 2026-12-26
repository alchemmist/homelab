# Monori PR previews

The protected Kosm controller targets `monori-beta` only. Each eligible same-repository PR gets its own database on `pg-internal`, retains it across updates and for 72 hours after merge, and requests immediate cleanup on unmerged closure. Only the API and bundled frontend run. Workload egress permits cluster DNS and PostgreSQL, not bank endpoints.

The reconciler runs every three minutes. The main-only `socrat-beta` Actions environment holds the dedicated Harbor writer. The namespace uses a separate pull-only robot via `beta-harbor-pull`. Rotate both robots before expiry.

New preview app pods without explicit affinity or a node selector prefer socrat-5, alongside pg-internal. This preference allows fallback and does not evict running previews. Check placement and memory requests after normal preview updates.
