# socrat-home: HTTP probes on the static index

## What was wrong

`socrat-home` is an nginx container that serves a ConfigMap-backed `index.html`
at `/`. It had no readiness or liveness probe, so a broken or mis-configured
container would continue to receive traffic indefinitely.

## Why an HTTP probe is safe here

The image is an unmodified `nginx:alpine` variant built from the repository's
own Dockerfile. Its default configuration listens on port 80 and the root
location (`/`) is served by a ConfigMap volume mount. There is no health-check
endpoint to invent: a plain `GET /` is exactly what the production Ingress
sends and what the application is expected to answer.

## What was added

* The container port is named `http` (was anonymous).
* `readinessProbe.httpGet` → `GET /` on port `http`.
* `livenessProbe.httpGet` → `GET /` on port `http`, `initialDelaySeconds: 15`
  to let nginx complete its first worker startup before liveness starts
  counting.

## What was deliberately not changed

* `runAsNonRoot`: nginx master binds port 80, which requires root. Switching
  to an unprivileged port requires changing the Service targetPort, the
  Ingress backend port, and the nginx config simultaneously. That is a
  separate change tracked as a known trade-off.
* `readOnlyRootFilesystem`: nginx writes `/var/cache/nginx` and
  `/var/run/nginx.pid` at startup. Adding those `emptyDir` mounts is possible
  but the chart currently receives no writable-path defects from the
  kube-linter policy, so it is out of scope here.

## Metric impact

Closes two kube-linter findings for `socrat-home`:
`no-readiness-probe` and `no-liveness-probe`.
