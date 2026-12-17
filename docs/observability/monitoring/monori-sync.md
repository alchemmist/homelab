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
