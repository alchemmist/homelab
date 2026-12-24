# Socrat Kosm platform pilot

The root [stack declaration](../../kosm.toml) is Socrat's entry point for
[the Kosm self-hosting work](https://github.com/markmelix/kosm/issues/99).
The first stack owns one image-backed HTTP canary. Its controller and the
Git sync identity are confined to the `kosm-platform-pilot` workload
namespace. The canary's `platform-pilot.invalid` domain and unmatched ingress
class provide a deliberately unrouted hostname. Verify HTTP over a local
port-forward to the generated Service.

## Commission the canary

Use the Kosm platform bootstrap from the upstream release that includes
`kosm-platform`. Pin its OCI digest and use the suspended CronJob for the
first sync. The pilot depends on the Kosm CRDs already installed by the
Socrat platform. It uses the controller image pinned in the
[pilot overlay](../../deploy/kosm-platform-pilot/kustomization.yaml).

1. Apply the reviewed platform bootstrap. Set the source ConfigMap values
   below in its operator overlay. Wait to enable the schedule until the
   first sync has passed.
2. Apply the pilot overlay to the authorized Socrat context. Supply
   `kosm-platform-pilot/kosm-harbor-pull` through the secret store with
   read-only access to the controller image. The test workload's public
   image uses no Harbor credentials. Wait for the pilot controller to
   become ready.
3. Start a test job from `cronjob/kosm-platform`. Check its logs for the
   expected Git commit. Verify that only the canary declaration was applied,
   and wait for `KosmService/nginx-unprivileged` in `kosm-platform-pilot`
   to become Ready. Port-forward its generated Service and verify HTTP 200.
4. Trigger another job after the first exits. Check that the service
   generation and underlying workload UIDs are stable. Enable the schedule
   through the bootstrap overlay after acceptance.

| Key                       | Value                                       |
| ------------------------- | ------------------------------------------- |
| `KOSM_STACK_REPOSITORY`   | `https://github.com/alchemmist/homelab.git` |
| `KOSM_STACK_BRANCH`       | `main`                                      |
| `KOSM_STACK_NAMESPACE`    | `kosm-platform-pilot`                       |
| `KOSM_STACK_IMAGE_PREFIX` | `docker.io/nginxinc`                        |

To pause reconciliation, suspend the CronJob and let any running job
finish. To remove the canary, suspend sync first, then delete only its
KosmService. Its owner references allow Kubernetes to remove its child
objects. Verify the pilot namespace before any cleanup.

## Transfer ownership

The canary's namespaced Role grants writes only to KosmService objects.
The next separately reviewed rollout can transfer a production workload
after comparing its current configuration with what Kosm reconciles.
For `socrat-home` that includes the mounted homepage and logging ConfigMaps,
replicas, placement, registry credentials, and routing. A second backend
allows testing before a route switch.

Kosm will ultimately own Argo CD's desired configuration. Before transferring
Argo CD, verify the upstream Kosm-managed install in a clean cluster and
inventory the live resources and their field managers. Move the declaration
and stop the former owner before enabling the new writer. A pilot that
writes a KosmService in its own namespace establishes Git-to-Kosm
reconciliation but does not establish production ownership transfer.
