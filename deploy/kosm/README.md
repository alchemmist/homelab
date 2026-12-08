# Kosm sandbox

Argo CD manages the controller and API in `kosm-test`. The separate
`kosm-buildkit` Argo CD Application manages a rootless BuildKit Deployment in
the same namespace. Kubernetes schedules the worker on an amd64 node.
The worker uses bounded resources and an ephemeral build cache.

BuildKit uses an internal ClusterIP Service. The network policy allows
incoming requests from the Kosm API, and cert-manager generates the private
CA and the server and client certificates. The API reads its client
certificate from `kosm-buildkit-client` and the worker address from
`kosm-builder`. Use the pilot only with trusted Dockerfiles because the
rootless worker runs without a separate process sandbox for each build.
After cert-manager renews the server certificate, restart the worker through
an Argo CD rollout to load the new certificate.

## Enable the API

1. Confirm the Authentik blueprint applied and add approved users to
   `kosm-developers`.
2. Provision `kosm-harbor-build` from a project-scoped pull/push robot and
   `kosm-harbor-pull` from a pull-only robot. Both are
   `kubernetes.io/dockerconfigjson` Secrets in `kosm-test`.
3. Check that the BuildKit certificates are ready and its Service has a ready
   endpoint. The worker must be able to reach Harbor and the public package
   sources used by application Dockerfiles.
4. Remove the zero-replica patch once these prerequisites are ready. Verify
   the API over the private cluster route.

## Public entrance admission

The public API Ingress is staged out of the overlay. Admit the exact API
hostname `kosm.apps.socrat.alchemmist.xyz` through the
[managed public-web procedure](../../tools/public_web_dns/README.md).
Verify the expected backend response and hostname/TLS on every eligible
entrance before publishing the name. Admit app names explicitly during the
pilot, starting with `hello.apps.socrat.alchemmist.xyz`.
