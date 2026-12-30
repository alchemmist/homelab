# GitHub stage handoff candidate (#1085)

This is an offline candidate, not an installed controller. Run one sidecar per
worker, never inside n8n. The two workers have different application identities,
Common vhosts, PostgreSQL databases, credentials and receipts. No changes to
GitHub registration, n8n Redis, trigger authentication or the fast alert path.

## Contract

The existing Service port and stage paths do not change. The gateway checks
`X-Worker-Token`, strips the push down to the repository, main ref and commit
pair, and retains only stage inputs in the private database. Model decisions,
rendered markdown and worker results are private: use restricted roles, backups
and approved retention. Do not log request/response data or SQL parameters.
The row is both outbox and receipt. Only its random UUID goes to `events`.
Confirmed persistent mandatory delivery, explicit ACK after PostgreSQL claim,
malformed ticket rejection to `dead`, and re-offer of live queued rows after
broker loss are independent of workflow completion.

A stage is unique per tenant, stage and head revision. Identical retries return
the stored JSON array. Conflicting inputs return 409, including a different
base for the same head. Non-main pushes return an empty array without a ticket.
Do not change write mode, prompt, code or policy under existing receipts.
Admission is per stage, not atomic across the workflow. A disconnect does not
cancel an accepted stage. Only unclaimed requests younger than 20 seconds may
start; expired requests are held, never silently reported successful. This is
intentional backpressure, not an unlimited backlog for slow model calls.

A timeout, invalid response or non-200 after claim is a hold. A crash may leave
`claimed` even before the local POST. Neither state can automatically run again.
Reconcile the execution, model and GitHub effects privately before deciding what
happened. Partial PR closure is possible. Never clear receipts to force replay.
Worker error bodies are not forwarded. A 503 or lost client response is not
proof that the stage was not executed.

## Reviewed image candidate

The offline generator accepts exactly
`harbor.socrat.alchemmist.xyz/homelab/push-dispatch@sha256:c9c121af15f89332c7fb32ac0c630dae8044773f3538acf361ba64435ceb5668`.
The linux/amd64 image was built from `Dockerfile`, `gateway.py` and `ledger.py`
at `669af5019ac5f45b1ea3013341c1329597b06ba9`. The registry manifest digest was
recomputed from the returned bytes and its config digest matched the tested
local image. This is not a signature or evidence of live consumption. For a
new release verify the source, run the offline suite against the built image,
verify the published manifest and update the pin and test together.

Provision `automation/push-dispatch-harbor-pull` via the approved pull-only
Harbor path before any cutover. It is an image pull reference for the two
patched Pods only, never a container mount, a push credential, or a change to
the namespace default ServiceAccount. Verify the actual imageID after rollout.

## Cutover gates

1. Resolve #1088 and reconcile worker ConfigMap drift. Verify loopback binding,
   stage projections, maximum sizes and timeouts against approved live versions
   with synthetic fixtures, including Wiki no-change and Blog dry-run paths.
   No production requests or workflow replay. Run `python -m unittest
   services.push_dispatch.tests.test_gateway` from the repository root with the
   pinned image dependencies and run `tests/medium/test_push_sidecar.py`.
2. Provision #1086 and verify per-worker policies, AMQPS trust, delivery,
   admission and headroom. Separately approve one private database per tenant,
   apply `schema.sql` once under its owner and grant the runtime only SELECT,
   INSERT and UPDATE on its own table. Require verified TLS, a dedicated
   `<tenant>-ledger` Secret with `DATABASE_URL` and `ca.crt`, and tested restore.
   Verify the `pg-common-push-ledgers` ingress policy before adding the sidecar.
   Only patched automation Pods with matching `app` and `socrat.io/push-ledger`
   values qualify for this grant to the Common primary on TCP 5432. The network
   boundary is the Pod, not the container or database. Keep credentials scoped
   to the gateway and verify database privileges separately. Remove the opt-in
   label on rollback; do not rely on strategic merge to remove omitted labels.
   No privilege on n8n tables. Restrict ingress to the n8n runtime and egress to
   the reviewed dependencies. No broker or database credentials in worker mounts.
3. Build the image from this directory. Review its provenance and digest. Run
   `python -m services.push_dispatch.sidecar TENANT IMAGE SOURCE OUTPUT` from the repository
   root to **print** two strategic merge patches. SOURCE is a private directory
   with the four reviewed Python modules from the live ConfigMap. The deployed
   servers ignore LISTEN_BIND. The generator verifies each byte digest, changes
   only the wildcard bind to loopback and writes a new immutable ConfigMap to
   an exclusive mode-0600 OUTPUT file. Keep this file private, verify the changed
   listener and required imports before approval; retain the old source for rollback. These are not standalone
   manifests or commands to apply to the cluster. Integrate with the verified
   owner source in a separate reviewed change. Never apply the historical
   deployment scripts. Confirm one Recreate replica, original write settings,
   worker listening only on loopback and Service targeting `handoff`. The new
   readiness probe checks the thread and original HTTP listener, not deliveries.
4. Fence admissions and drain old requests before changing either endpoint.
   No overlap of direct and queued delivery. Start with Blog (writes disabled).
   Verify natural receipts, ACKs, row states and absence of unexpected effects
   before a separate Wiki window. Check queued age, stale claims, holds and DLQ;
   empty queues alone are not acceptance. For rollback fence first, reconcile
   outstanding effects, restore both Service target and worker binding together,
   then resume. Preserve database, Secrets and queues.

## Isolated ledger bootstrap

`bootstrap.sql` is a one-shot psql input, **not** an Argo hook. It needs a
separately approved, fresh target per worker. On the verified writable Common
endpoint, start in `postgres` with psql `-X`, set `tenant` to exactly
`blog-updates-worker` or `wiki-openapi-worker` and use `-f` with the original
file path so `schema.sql` resolves relative to it. Do not wrap CREATE DATABASE
in a transaction. The target names are `blog_updates_ledger` and
`wiki_openapi_ledger`. Check the cluster identity, active writer, streaming
standby, backup coverage, maintenance window and name availability first.
The script does not identify a cluster for you. Never point a rehearsal at
production.

Each database starts closed. PUBLIC loses database access before connections
are allowed. The owner and the connection-limited `_app` role have NOLOGIN,
no password and no shared membership. Only the matching tenant can be stored.
Runtime grants allow SELECT plus specific INSERT and UPDATE columns, not
rewriting request bodies, DELETE or DDL. Verify each statement's result.
An interruption can leave inert roles or a partial database: stop, inventory
and reconcile manually. Do not drop resources or rerun against existing names.

Before enabling any login, confirm the rendered Common HBA rules are effective
on both members and no earlier rule overrides them. Require SCRAM over verified
TLS for the matching database and rejection for non-TLS and other databases.
A NetworkPolicy cannot provide database isolation. Keep the owner NOLOGIN.
Use the approved Secret delivery path for the app role; this script neither
issues credentials nor starts a worker. Disable and drain app sessions before
removing HBA protections. Preserve both databases and their backups.

For rehearsal use a disposable PostgreSQL instance with no TCP listeners.
Exercise the real Ledger submit, duplicate, claim, finish and receipt methods
using only synthetic inputs. Verify mutation denials, then dump and restore
into a fresh isolated database and compare complete rows and column grants.
Revoke PUBLIC database access on the restore target separately before exposure;
a table-only restore is not a database ACL restore. This rehearsal does not
establish continuous production backups, AMQPS delivery or workflow completion.

## Worker network boundary

From the repository root, `python -m services.push_dispatch.network TENANT`
prints a standalone NetworkPolicy, not a patch. Review and provision it before
adding the `socrat.io/push-ledger` Pod label. Verify no current direct worker
matches both labels. Keep the policy in place through a fenced rollback until
all patched Pods have stopped. NetworkPolicy allows are additive; audit all
other matching policies and verify actual enforcement and Service translation.

Only automation n8n main and worker Pods should reach TCP 8081. The Pod needs
CoreDNS, Common AMQPS, the Common PostgreSQL primary, LiteLLM and GitHub API
HTTPS. Wiki also installs pinned PyYAML at startup. The IPv4 snapshot is from
GitHub `/meta` (`api`) and the four A records shared by `pypi.org` and
`files.pythonhosted.org` from the Wiki worker on 2026-12-26. Recheck both the
published ranges and owner DNS before rollout and after endpoint changes.
Stop on drift rather than widening to arbitrary Internet access. Shared IPs
are not host authentication; keep certificate and hostname checks. The rules
apply to the whole Pod, not individual containers. Do not mount gateway
credentials in the worker. A successful API dry run does not prove traffic
will pass: repeat non-serving transport checks under these policies first.
