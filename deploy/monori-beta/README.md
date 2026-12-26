# Monori PR previews

The protected Kosm controller targets `monori-beta` only. Each eligible same-repository PR gets its own database on `pg-internal`, retains it across updates and for 72 hours after merge, and requests immediate cleanup on unmerged closure. The preview includes a local sync worker. In addition to cluster DNS and PostgreSQL, preview workloads can reach public IPv4 destinations on TCP port 443 for provider APIs and browser sign-in. This is a port rule, not TLS inspection or a domain allowlist: PR code can send data to arbitrary public servers. Use only trusted revisions and test data. The rule excludes private, shared, link-local and other special-use networks.

The reconciler runs every three minutes. The main-only `socrat-beta` Actions environment holds the dedicated Harbor writer. The namespace uses a separate pull-only robot via `beta-harbor-pull`. Rotate both robots before expiry.
