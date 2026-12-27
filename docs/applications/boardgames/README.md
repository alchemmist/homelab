# Boardgames rollout

The `boardgames` Argo CD application creates the namespace and the nested
`boardgames-content` application. The latter must sync the public repository's
`main` revision and create all four ConfigMaps (`boardgames-web`,
`boardgames-assets`, `boardgames-fonts`, `boardgames-data`) before nginx can
start. During initial reconciliation, pods can wait for these required volumes.
For a `FailedMount` event, check the content application's sync errors and
ConfigMap names first. Kubernetes retries the mounts automatically.

Readiness checks `/data/games.json` on the default virtual host. A page without
its collection is not a usable release. Keep the volumes required and mounted
as directories so hourly updates propagate without restarting nginx.

Before retiring Pages, verify both replicas, the collection, the apex redirect
including path and query, and trusted HTTPS for both names. Coordinate HTTP-01
routing with the DNS owner; restore the previous Pages records if validation
fails. Keep the Pages domain configured throughout the rollback window.
