# Hand socrat-home from Argo CD to Kosm

The root [Kosm stack](../../kosm.toml) manages the production
`socrat-home` Helm chart using the same release name, namespace and values
as its Argo CD Application. The handoff preserves the existing Deployment,
Service, ConfigMaps, ServiceAccount and Ingress. Keep the Application
registered with reconciliation suspended during acceptance. Kosm applies
the chart's rendered fields with server-side apply and can reclaim those
fields from the previous manager.

## Prepare before merging the handoff

1. Merge [the Kosm bootstrap change](https://github.com/markmelix/kosm/pull/100)
   first and verify its self-hosted release workflow published the platform
   image. Pin the published digest in the operator bootstrap overlay.
2. Apply the upstream suspended bootstrap and the [namespaced permissions](../../deploy/socrat-home/kosm-access.yaml)
   to the authorized production context. Configure `KOSM_STACK_REPOSITORY`
   as `https://github.com/alchemmist/homelab.git` and `KOSM_STACK_BRANCH`
   as `main`. Leave `KOSM_STACK_NAMESPACE` and `KOSM_STACK_IMAGE_PREFIX`
   empty because this stack manages a Helm module.
3. Confirm `socrat-home` has no Argo sync operation in progress. Compare
   the branch render below with Argo's current desired manifests and the
   live chart-owned fields. Check the image digest, replica count, pod
   template, existing Service and Ingress names, TLS Secret and public
   hostname. Resolve unexpected differences before the handoff. Record
   the Deployment, Service and Ingress UIDs for comparison after applying.

```sh
helm template socrat-home charts/socrat-home \
  --namespace socrat-home --values deploy/socrat-home/values.yaml
```

## Take ownership and check production

After merging, wait for the root Argo Application to deliver the
`skip-reconcile` annotation to `argocd/socrat-home`. Verify the live
Application has the annotation, automated sync is disabled and no operation
is running. Then start a job from the suspended Kosm CronJob.

```sh
kubectl -n kosm-platform create job kosm-socrat-home-first --from=cronjob/kosm-platform
kubectl -n kosm-platform wait --for=condition=complete job/kosm-socrat-home-first --timeout=300s
kubectl -n kosm-platform logs job/kosm-socrat-home-first
kubectl -n socrat-home rollout status deployment/socrat-home --timeout=180s
```

Check the expected Git SHA in the logs and both ready replicas. Compare the
recorded resource UIDs. Verify the existing public HTTPS homepage and
its static assets, with hostname and TLS checked through each eligible
public entrance. Enable scheduled reconciliation through the bootstrap
overlay after these checks.

To return ownership to Argo, suspend the CronJob, wait for any active sync
job to exit, and revert the handoff in Git. Verify the root Application
restores the original `socrat-home` sync policy and the public site
continues to serve. Keep the existing workloads and TLS Secret during
the transfer in either direction.
