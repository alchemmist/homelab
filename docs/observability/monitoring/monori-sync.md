# Monori bank sync

Use Grafana dashboard `monori-bank-sync`. The first rollout needs only existing
namespace logging. Filter Loki with `{k8s_namespace_name="monori"} |= "bank_sync "`
and follow one random `trace_id` from launch to failure or browser completion.
The ID is not a user, connection or public run identifier. `connection_busy` is
an API refusal before launching a second browser. A completed browser trace is
not a ledger commit or evidence that the bank returned the entire period.

## Commissioning Tempo

1. Release the instrumented worker first. Do not enable screenshots, export page
   content, retrieve credentials, or launch real bank operations to test telemetry.
2. With platform approval, provision the dedicated `otel-app-tls-monori` client
   leaf and mirror through the existing `ansible/playbooks/otel-application-credentials.yml`
   process. Review the shared playbook scope before running it. Provision the
   source and target before updating the mirror. Named leaf renewal can restart
   `monori-sync`; choose an idle maintenance window. No CA key is distributed.
3. Check issuance, mirror success and target presence by metadata only. In a
   reviewed GitOps change enable `observability.traces` in `deploy/monori/values.yaml`.
   Never substitute another application's credentials. The worker alone uses
   OTLP/HTTP over verified mTLS to the existing application ingress.
4. Check `monori` readiness and the next owner-initiated run. Match the Loki
   ID in Tempo, service `monori-sync`, span `bank.sync`. Spans are batched at
   browser exit and subject to existing sampling. A parked worker may not yet
   have exported a trace. Record evidence without sensitive payloads.

Rollback: set `observability.traces: false` through GitOps. Logs and the dashboard
remain usable. Disable `observability.dashboard` independently if necessary.

## T-Bank issuer failures

A `tls_untrusted` event before login is not an account binding problem. The
production override `tbankFirefoxTrust` requires a sync image with Playwright
Firefox (Monori `022388c7` or later). Only monori-sync mounts the immutable
public NSS database read-only. Only the disposable T-Bank browser profile
receives this extra TLS root, which applies to every site in that browser.
Neither the system roots nor the Yandex browser change. Switching browsers may
require fresh sign-in. Roll back by setting `tbankFirefoxTrust: false` before
rolling back to a Chromium-only image. Do not start a bank login to test rollout.

Generate `charts/monori/files/tbank-cert9.db` from a new empty directory using
Monori's `sh scripts/prepare-tbank-trust.sh "$new_dir"`. Copy **only** `cert9.db`,
never a user profile or key database. Verify a copy in a fresh scratch profile: launch Playwright Firefox
offline once against that directory and close it so NSS initializes its own
key database. Do not copy in an unrelated key database. Then check with
`certutil -L -d sql:.` (only Russian Trusted Root CA, trust `C,,`) and
`certutil -L -d sql:. -n 'Russian Trusted Root CA' -r | openssl dgst -sha256`.
The DER SHA-256 is `d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31`;
verify independently before replacing it. The root expires 2032-02-27. The
ConfigMap name hashes the entire database so updates roll the worker.

## Owner-requested masked screenshots

Enable `monoriPreviews` only after deploying the storage-aware API and masked
worker. Never enable local preview flags. This feature is independent of tracing;
do not attach images, object keys or signed headers to telemetry or tickets.

1. Provision an unversioned, non-public RustFS bucket `monori-bank-previews`.
   Use a dedicated machine identity with **only** `s3:PutObject` on
   `arn:aws:s3:::monori-bank-previews/v1/*`. No public reader, ACL, listing,
   delete or GET grant. Require an enabled S3 expiration rule with prefix `v1/`
   and `Days: 1` before accepting writes. Confirm lifecycle by reading it back;
   expiration is asynchronous, not a hard 24-hour deletion guarantee. Check a
   synthetic object after the expiration window and monitor storage usage.
2. Provision immutable Secret `monori-bank-preview` in namespace `monori` out of
   band. Use two independently generated Fernet keys (`transport` and `storage`)
   plus the writer credentials (`access`, `secret`). Do not reuse bank session,
   platform or root keys. Only `transport` is shared with the sync worker.
3. Reconcile only the new `rustfs-monori-previews` NetworkPolicy in the manual
   RustFS application, not unrelated pending resources. The API uses signed HTTP
   inside the cluster on TCP 9000; screenshots are encrypted before transit.
   Then enable the Monori values. Each capture replaces one opaque object per
   run. Closing a tab clears the view, not the lifecycle-managed object.
4. Disable Monori previews first to roll back. Remove only the dedicated ingress
   after the API stops writing. Preserve the lifecycle policy for existing objects.

## API startup traces

The API uses a separate `otel-app-tls-monori-api` client leaf and the independent
`observability.apiTraces` switch. Never reuse the worker identity. Release the
instrumented API before activation.

Use `python scripts/monori-api-credentials.py` to render only the dedicated
Certificate, ServiceAccount, named Roles, RoleBindings, ConfigMap and CronJob.
Review a server-side dry run in Socrat. Create the empty target Secret only if
absent (`kubectl -n monori create secret generic otel-app-tls-monori-api`), then
apply the reviewed render. Do not apply the shared credential playbook for this
API-only operation. The independent `otel-monori-api-credentials` mirror can
read one source leaf and update one target, not deployments. It runs every 30
minutes; use a named Job from that CronJob for commissioning. Check Ready status,
verified job output and the target annotation by metadata only. After renewal,
verify new TLS connections and trace receipt; use a reviewed GitOps restart of
`monori-back` if a stale connection persists.

Only then enable `observability.apiTraces` in `deploy/monori/values.yaml` via
reviewed GitOps. Check readiness and match `monori_load` log trace IDs to
Tempo service `monori-api`. Disable the same switch to roll back API export.
