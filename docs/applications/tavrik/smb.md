# Tavrik test SMB share

## Scope and acceptance

Provide a standalone authenticated SMB share in the existing Tavrik Argo
Application so the application team can test its future corporate-file-server
adapter. This is a test service, not corporate DFS, Active Directory or a backup.
The existing web photo volume and application configuration remain unchanged.

The public test boundaries are Helm rendering and authenticated SMB operations.
Acceptance requires:

- An opt-in single-replica Recreate Deployment, internal TCP 445 Service and a
  separate retained 20Gi local-hdd claim on socrat-5.
- Only Tavrik web pods and explicitly labelled Tavrik SMB test clients in the
  same namespace can connect. No public ingress, host port or host mount.
- Credentials come from an existing Secret; anonymous and wrong-password access
  are denied. SMB1 is disabled and SMB3 encryption is required.
- An authenticated client can write, read and rename an original; a fresh server
  container using the same volume can read identical bytes after replacement.
- Disabling the feature omits its resources from the render; the live claim is
  protected from pruning and deletion;
  existing web/storage contracts still pass.

The chart defaults to disabled. The release opts in; before merge the operator
must provision Secret `tavrik-smb` with key `password` in namespace `tavrik`.
No cluster writes or application storage migration are part of this PR.

## Connection and credentials

Endpoint: `//tavrik-smb.tavrik.svc.cluster.local/photos`, TCP 445, user `tavrik`.
The password must be a nonempty single-line random value, delivered privately.
With `smb.clientEnabled: false`, only the Samba pod mounts it. Enabling the
reviewed application adapter also mounts it in the backend, as described below.

For an operator-authorized client pod use both labels
`app.kubernetes.io/instance=tavrik` and
`app.kubernetes.io/component=smb-client` in namespace `tavrik`. Other namespaces
are not admitted. Cluster NetworkPolicy enforcement must be verified at rollout.
The server has no outbound network allowance. No discovery, domain join or
corporate routing is configured.

## Runtime and lifecycle

The upstream Samba image is pinned by digest. Its default entrypoint is replaced
with the chart's small startup script and explicit configuration. Samba runs as
UID/GID 10002 with a read-only root filesystem, all capabilities dropped,
RuntimeDefault seccomp, no privilege escalation and no service-account token.
This preserves the namespace's restricted Pod Security policy. The process listens
on unprivileged TCP 1445; the ClusterIP Service exposes TCP 445.

Kubelet applies fsGroup 10002 to the retained share. Account mappings come from
the ConfigMap; the password database and Samba state are rebuilt in a bounded
memory-backed emptyDir. Only the share persists. New SMB-created files use mode 0600
and directories 0700; kubelet fsGroup processing can adjust group permissions. Password provisioning uses pdbedit as the service user;
no root account creation or privileged init container is required.

A config checksum rolls the pod when configuration changes. After rotating the
Secret, the operator must explicitly restart this Deployment; merely changing
the projected Secret does not update Samba's password database. Pod probes check
the listener only, not authenticated storage access.

The 20Gi claim is a planning request, not a local-path quota or backup. This is
single-node test storage, without an HA or disaster-recovery claim. Use synthetic
photos until capacity, backup and recovery have been accepted. Do not mount the
existing `tavrik-photos` claim into Samba or expose real pilot photos by accident.

Argo follows main automatically. Merging with `smb.enabled: true` deploys the share;
a missing Secret leaves the SMB pod unready. Prepare the Secret before merge.
For rollback set the SMB Deployment to zero replicas through reviewed Git before
removing the feature: Argo has pruning disabled, so `smb.enabled: false` alone
does not stop already deployed resources. Removal of the workload/Service/policy
requires a scoped operator cleanup; preserve the PVC and never prune the entire
Application. Retained storage is not a backup.

## Verification

```sh
helm lint charts/tavrik -f deploy/tavrik/values.yaml
uv run pytest -q tests/medium/test_tavrik_chart.py tests/medium/test_tavrik_smb.py
uv run python -m tests.support.tavrik_smb_smoke
```

The manual smoke requires local Docker and Helm, starts only disposable resources,
uses generated credentials and synthetic bytes, and never contacts the cluster.
It checks authentication denial, protocol constraints, upload/rename/readback and
persistence after replacement. It cannot certify Kubernetes network isolation,
local-hdd provisioning, corporate DFS or the future Tavrik SMB adapter.

After reconciliation, verify the mounted claim, authenticated write/read and
replacement persistence from an allowed test pod; repeat access from an unrelated
namespace and an unlabelled Tavrik pod and require denial. Inspect capacity and
permissions. A Healthy Deployment alone is not storage acceptance.

## Application client activation

After the application release containing the synchronous SMB adapter passes CI
and review, `smb.clientEnabled` connects the backend to this share. The default
is false. Activation keeps the existing local photo/runtime PVCs and mounts only
the password key of the existing SMB Secret into the backend, read-only, with
mode 0440 and the web pod's fsGroup 10001. Frontend, VPN and migration containers
must not receive this credential.

Acceptance: the rendered backend selects SMB, reaches the internal Service on
TCP 445, reads the password by file path and keeps the existing local photo root.
The client timeout is twenty seconds and backend and frontend readiness allow twenty-five seconds for the
probe; liveness remains independent of SMB. Enabling the client requires the
SMB service to be enabled. This client configuration targets the chart-owned
standalone Samba service, using its fixed WORKGROUP domain. External corporate
SMB/DFS endpoints and domain credentials require a separate integration change.
Do not merge activation until the reviewed application
image has been published and its migration has reconciled.

The application stores the destination identity with each photo set. Retain the
SMB configuration and volume after writing real sets. Switching the backend back
to the old local-only image or disabling client selection makes those sets
unavailable; it is not a data-preserving rollback. Preserve both archives and use
a reviewed access/migration plan if reverting after SMB writes.

## Service-name readiness regression

The standalone fixture must accept its Kubernetes Service name within the
original five-second process deadline even though server DNS egress is
blocked. Samba advertises DFS hosting by default. Resolving a client-facing
Service name during tree connection added about five seconds before the command
could run: direct SMB succeeded in 5.1 seconds while application readiness failed.
Using the server's own name took about 0.1 seconds with the same credentials.

This test share hosts no DFS referrals. Disable `host msdfs` on this server;
keep SMB3 encryption and denied server egress. The current twenty-second client
timeout workaround and readiness budgets remain unchanged by this fix. Corporate
DFS remains a separate integration acceptance task.
The disposable smoke uses the Service FQDN with an explicit destination IP and
unreachable server DNS. It requires connection in under three seconds and also
checks encrypted upload/readback, rejected credentials and persistence.
See the [Samba host msdfs contract](https://www.samba.org/samba/docs/current/man-html/smb.conf.5.html#HOSTMSDFS).
