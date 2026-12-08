# Kosm sandbox

Argo CD installs the Kosm controller and HTTPS API in `kosm-test`. The
`*.apps.socrat.alchemmist.xyz` record routes the API and sandbox applications to
the HOME entrance. Publish the zone change through the
[public DNS procedure](../../docs/network/public-entry/public-dns.md).

## Enable the API

1. Merge the API changes into Kosm `main` and run **Publish controller**. Update
   the source revision in [kustomization.yaml](kustomization.yaml) and pin the
   controller and API to the published digests.
2. In Authentik, provision the public OIDC client `kosm-cli` under the
   application slug `kosm`. Register the strict callback
   `http://127.0.0.1:43873/callback`, use the existing MFA flow, and authorize
   the `kosm-developers` group. Signed access tokens must carry the group names
   in `groups`.
3. Provision a private BuildKit worker on a dedicated host. Configure mutual
   TLS and restrict access to the Kosm API. The worker's server certificate
   must have the DNS SAN `kosm-buildkit`.
4. In `kosm-test`, create ConfigMap `kosm-builder` with key `address` and value
   `tcp://<private-builder>:1234`. Create Secret `kosm-buildkit-client` with keys
   `ca.crt`, `tls.crt`, and `tls.key`. Set `kosm-harbor-build` from a
   project-scoped pull/push robot and `kosm-harbor-pull` from the pull-only
   robot. Both registry Secrets use the `kubernetes.io/dockerconfigjson` type.
5. Remove the zero-replica patch once the images and prerequisites are ready.
   Let Argo CD roll out the API and check its HTTPS health endpoint. A member
   of `kosm-developers` can then run `kosm login` followed by `kosm deploy`.

The API uses the namespace-scoped `kosm-api` ServiceAccount. Users sign in with
their personal Authentik accounts. The API and workers use operator-provisioned
credentials. The [Kosm setup guide](https://github.com/markmelix/kosm/blob/bffd85f2cae81e1f24dfed950561790c294db956/install-remote/SETUP.md)
has the configuration details.
