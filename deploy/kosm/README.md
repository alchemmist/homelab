# Kosm sandbox

Argo CD stages the Kosm controller and API in `kosm-test`. The API starts at
zero replicas with its public Ingress excluded from the overlay.

## Prepare the API

1. Merge [Kosm PR #5](https://github.com/markmelix/kosm/pull/5) and run
   **Publish controller**. Update the source revision in
   [kustomization.yaml](kustomization.yaml) and pin both published image digests.
2. The Authentik blueprint creates the public `kosm-cli` provider, the `kosm`
   application, and the `kosm-developers` group binding. Add approved users to
   the group and verify that the signed access token carries the `groups`
   claim. The blueprint leaves group membership to the identity operator.
3. Start the [BuildKit Compose service](builder/compose.yaml) on a dedicated
   private VM or build host. It runs Dockerfiles and builds images on behalf of
   authenticated Kosm users. A network firewall must limit TCP port 1234 to
   the Kosm API's egress addresses. Restrict outbound access to the registries
   and package sources this sandbox needs.
4. In `kosm-test`, create ConfigMap `kosm-builder` with key `address` and value
   `tcp://<private-builder>:1234`. Create Secret `kosm-buildkit-client` with keys
   `ca.crt`, `tls.crt`, and `tls.key`. Set `kosm-harbor-build` from a
   project-scoped pull/push robot and `kosm-harbor-pull` from a pull-only
   robot. Both registry Secrets use the `kubernetes.io/dockerconfigjson` type.
5. Remove the zero-replica patch after publishing the images and provisioning
   the dependencies. Check API readiness over the private cluster route.

The API uses the namespace-scoped `kosm-api` ServiceAccount. Users sign in with
their personal Authentik accounts. The API and workers use operator-provisioned
credentials. The [Kosm setup guide](https://github.com/markmelix/kosm/blob/6fc661eecd0fe14eec0619e82e9ddc3d2cc05ba2/install-remote/SETUP.md)
has the configuration details.

### BuildKit host settings

Set `BUILDKIT_BIND_IP` to an address on the private build network and
`BUILDKIT_TLS_DIR` to a directory containing `client-ca.crt`, `server.crt`,
and `server.key`. The server certificate must include the DNS SAN
`kosm-buildkit`. Grant the container's UID 1000 read access to those files on
the build host. Use a separate TLS client certificate and key for the API.
Keep TLS keys outside Git. The rootless container uses relaxed process sandbox
settings and belongs on a dedicated worker with no other workloads.

## Public entrance admission

Admit the exact API hostname `kosm.apps.socrat.alchemmist.xyz` through the
[managed public-web procedure](../../tools/public_web_dns/README.md) before
removing the Ingress gate. Probe the expected backend response and valid
hostname/TLS on every eligible entrance. Publication must prefer HOME, then
Moscow, then NL, and retain the prior answer when none passes.

Admit application names explicitly during the pilot, starting with
`hello.apps.socrat.alchemmist.xyz`. Each public name needs an approved response
and TLS probe. A shared sandbox canary and automatic application name admission
can be reviewed separately.
