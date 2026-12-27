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

## HOME HTTP redirect

The `boardgames-http` Traefik route on `web` redirects both names directly to
HTTPS on `www`. It has no application backend and excludes the HTTP-01 solver
prefix. The two `websecure` Ingresses still own TLS and certificate requests.

After reconciliation, check both first hops without following redirects:

```sh
for host in antropophag.ru www.antropophag.ru; do
  curl -sS -o /dev/null -D - "http://$host/data/games.json?check=1&n=2"
  curl -sS -o /dev/null -D - "http://$host/.well-known/acme-challenge/absent-probe"
done
```

Expect 301 with `Location: https://www.antropophag.ru/data/games.json?check=1&n=2`
and no redirect for the absent challenge (normally 404). This is not a renewal
check. Recheck trusted HTTPS: apex 301 and www collection 200.

To roll back, revert the redirect in Git. Automated pruning is disabled; after
reconciliation, arrange targeted removal of only `IngressRoute/boardgames-http`
then `Middleware/boardgames-https` in `boardgames`. Leave TLS and DNS intact.
