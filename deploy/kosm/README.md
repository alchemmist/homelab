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
3. Provision a dedicated private VM or build host with Docker Compose and
   restrict inbound port 1234 to the Kosm API. Use the Ansible playbook below
   to install and start the BuildKit worker.
4. Use the playbook's `cluster` tag to provision the builder address, mutual
   TLS client credentials, and scoped Harbor credentials in `kosm-test`.
   The namespace must already exist before applying these resources.
5. Remove the zero-replica patch after publishing the images and provisioning
   the dependencies. Check API readiness over the private cluster route.

The API uses the namespace-scoped `kosm-api` ServiceAccount. Users sign in with
their personal Authentik accounts. The API and workers use operator-provisioned
credentials. The [Kosm setup guide](https://github.com/markmelix/kosm/blob/842ca457b3b6ec1ee87cf554801e69b2e9518a12/install-remote/SETUP.md)
has the configuration details.

### Provision with Ansible

From `ansible/`, use a dedicated operator inventory containing exactly one
host in `kosm_builders`. Keep inventory variables containing paths to private
files outside Git. Run only the matching tag for each phase.

```sh
ansible-playbook -i /path/to/kosm-inventory.yml playbooks/kosm.yml --tags builder
ansible-playbook -i /path/to/kosm-inventory.yml playbooks/kosm.yml --tags cluster
```

The `builder` tag uses the following inventory variables:

- `kosm_builder_private_ip` is an RFC 1918 address assigned to the worker.
- `kosm_builder_tls_source` is a local directory containing `client-ca.crt`,
  `server.crt`, and `server.key`. The server certificate must include the DNS
  SAN `kosm-buildkit`.
- `kosm_builder_network_ready` records that the private network and firewall
  are in place. Restrict outbound access to the registries and package sources
  the sandbox needs.

The playbook installs and starts the [BuildKit Compose service](builder/compose.yaml).
The rootless container uses relaxed process sandbox settings and belongs on a
dedicated worker with no other workloads. It receives the server TLS files.
Kubernetes and Harbor credentials remain with the API.

The `cluster` tag uses operator-local variables:

- `kosm_operator_kubeconfig` points to a kubeconfig authorized to create and
  patch the Kosm namespace configuration.
- `kosm_buildkit_address` is the reachable `tcp://<private-builder>:1234` address.
- `kosm_buildkit_client_tls` points to the directory containing the server trust
  root `ca.crt`, API client certificate `tls.crt`, and client key `tls.key`.
- `kosm_harbor_build_config` and `kosm_harbor_pull_config` point to Docker
  configuration files for the project-scoped pull/push and pull-only robots.

The namespace resources created by this play are the `kosm-builder` ConfigMap
and the `kosm-buildkit-client`, `kosm-harbor-build`, and `kosm-harbor-pull`
Secrets. Keep keys and registry credentials outside Git.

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
