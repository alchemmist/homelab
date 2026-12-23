# Monori PR previews

The protected Kosm controller targets `monori-beta` only. Each eligible same-repository PR gets its own database on `pg-internal`, retains it across updates and for 72 hours after merge, and requests immediate cleanup on unmerged closure. Only the API and bundled frontend run. Workload egress permits cluster DNS and PostgreSQL, not bank endpoints.

The controller is staged at zero and the reconciler suspended until the private `monori-beta` Harbor project is provisioned. Install a dedicated pull-only Docker config as `monori-beta/beta-harbor-pull` and a separate writer in the main-only Monori `socrat-beta` Actions environment. Never reuse production or Wishlist credentials. Enable both components in Git only after verifying these identities and landing the trusted publication workflow on Monori main.
