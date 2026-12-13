# Job attempt identity and evidence gaps

For an alert carrying `job_name`, collect the current Job and candidate pods
before rule, metric and repository lookups. The alert pod, container, host and
service may describe a scrape exporter. Never use them to guess a failed attempt.

1. Read the namespaced Job once. Verify the name and namespace, an explicit
   `job_uid` when supplied, and creation no later than the alert start. This is
   live evidence, not a reconstruction of a deleted historical object. Without
   a UID on the alert, the timestamp check only rules out later replacements.
2. Use the existing bounded `job-name` query to discover candidates. Keep at most
   five. Require a pod UID and one controlling batch/v1 Job reference matching
   the live UID and name. An optional CronJob lookup cannot invalidate a verified
   Job. A truncated page is not proof that there are no other attempts.
3. Among sampled failed pods, prefer the most recently created, breaking ties by
   name. Query Loki only for that namespace, pod and a single nonzero terminated
   container. Do not use a successful retry, a host fallback, namespace error
   counts, or service-wide trace search as evidence of that failure. Loki filters
   by name, not UID; a query result is not cryptographic proof of log origin.
4. Check the private deployment artifact for projected exit code, reason, times,
   image ID and owner chain. No termination messages, environment or raw API
   responses are added to that projection. Use the existing private log artifacts
   for exception context; do not copy production payloads into GitHub.

| Observation | Interpretation and next check |
| --- | --- |
| `KUBERNETES_HTTP_403` / `KUBERNETES_HTTP_404` | Denied / resource not found. Check the artifact source: a missing optional CronJob does not mean the Job was missing. |
| `KUBERNETES_READ_TIMEOUT`, `KUBERNETES_READ_DNS`, `KUBERNETES_READ_TLS`, `KUBERNETES_READ_CONNECTION` | Transport class, not a root cause. Compare API health, resolver and worker egress with the live default/kubernetes EndpointSlice. Never disable TLS verification. |
| `KUBERNETES_READ_INVALID_JSON` / `KUBERNETES_READ_FAILED` | Unparseable response / unclassified I/O failure. No raw exception text is published. |
| `NO_CURRENT_PODS_FOR_INCIDENT` | No current candidates; inspect queue delay and retention. Do not infer the reason for absence. |
| `JOB_IDENTITY_NOT_VERIFIED`, `JOB_POD_OWNER_MISMATCH`, `JOB_NO_VERIFIED_ATTEMPTS` | Identity missing or conflicting. A rejected candidate can coexist with a valid one. |
| `JOB_NO_FAILED_ATTEMPT`, `JOB_CONTAINER_NOT_VERIFIED` | No sampled failed pod or no unique nonzero terminated container. Inspect status and sample truncation; raw logs intentionally withheld. |

For #961 compare matched alert families over equal observation windows. Report
Job observations, verified failed pods, unique failed containers, usable error
samples and each gap separately. Count attempts and episodes separately. Do not
replay production jobs or broaden permissions to improve the coverage ratio.
