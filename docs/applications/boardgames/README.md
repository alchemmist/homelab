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

## Same-origin covers

`deploy/boardgames/media.yaml` starts with **zero reader replicas and a suspended
CronJob**. Do not release the matching frontend before completing the steps below.
Both boardgames applications track `main` automatically. The `rustfs` application
requires a separate authorized manual reconciliation.

1. Prepare a private `boardgames` bucket on the existing RustFS service. In the
   `boardgames` namespace provide two Secrets, each with `AWS_ACCESS_KEY_ID` and
   `AWS_SECRET_ACCESS_KEY`. Use separate machine identities and grant only:
   - `boardgames-media-writer`: `s3:ListBucket` on `arn:aws:s3:::boardgames` (to
     distinguish missing keys), `s3:GetObject` and `s3:PutObject` on
     `arn:aws:s3:::boardgames/*`.
   - `boardgames-media-reader`: `s3:GetObject` on `arn:aws:s3:::boardgames/manifest.json`
     and `arn:aws:s3:::boardgames/covers/*`. No list, originals or writes.
   Keep anonymous access disabled. Verify the denials and do not use root credentials.
2. Review the rendered `rustfs-boardgames-media` NetworkPolicy and reconcile only
   that new policy from the RustFS application. It allows TCP 9000 to RustFS from
   the two media pod labels in `boardgames`, not the web pods. Confirm the writer
   can reach `cf.geekdo-images.com` over HTTPS. This change does not add a VPN
   client or change shared routing.
3. Provision `boardgames-media-ghcr` in `boardgames` as an image pull Secret
   with read-only package access. Verify cluster pull access to the private GHCR
   image built from `Antropophag/my-boardgames` revision `6e949bc`. Keep both
   workloads pinned to the same reviewed digest. Set `suspend: false` in Git. The sync job reads
   `boardgames-data` at minute 15 each hour. It has a 30-minute deadline and cannot
   overlap another scheduled run. Wait for successful publication of `manifest.json`.
   A failed download leaves the prior manifest in place. Check the new collection
   against the manifest; the two update paths are asynchronous.
4. Set `boardgames-media` replicas to 2 in Git. Verify both readers and the web
   rollout. Nginx resolves the ClusterIP Service at startup (sync wave -1); bump
   the web pod's config revision on subsequent nginx config changes. `/healthz`
   tests the reader process only, not the bucket. Check the public paths below
   using GET and HEAD before merging the frontend change:
   - `/images/manifest.json`: 200, JSON, `Cache-Control: no-cache`.
   - A listed `/images/covers/<hash>-<width>.webp`: 200, decodable WebP,
     `Cache-Control: public, max-age=31536000, immutable`.
   - `/images/originals/<hash>` and `/images/healthz`: 404.
5. After frontend rollout, check first-cover paint and repeat visits from Russian
   residential and mobile networks without VPN. Verify in browser network traces
   that images load only from `www.antropophag.ru`.

For rollback, revert the frontend first. Suspend the CronJob in Git and wait for
any active job to finish before scaling readers down. Retain the bucket, Service
and policy while the web configuration depends on them. Do not prune storage.
