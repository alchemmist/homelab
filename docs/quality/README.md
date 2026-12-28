# Quality Graph in Socrat

**[Quality Graph → quality-graph.xyz](https://quality-graph.xyz/)** is the upstream reference. This page describes our graph: what it checks, where the results appear and which file to change.

## What runs here

Our [graph declaration](../../qg.yaml) defines the blocking nodes. Read `needs` as a prerequisite, not a suggested order. Cheap checks fan out from `graph`; later nodes join several of those branches, the same shape as the monori review flow and the lazy-tmux packaging gate.

| Prerequisite | Nodes | What they check |
| --- | --- | --- |
| None | `graph` | Generated workflows and manifest match their sources; repository contracts, strict policy and selected Python checks pass. |
| `graph` | `python` | Full Python audit: Ruff lint and formatting, strict mypy, source comments and workflow scripts. See `reports/python.json`. |
| `graph` | `docs-language`, `yaml`, `javascript`, `shell`, `docker`, `secrets`, `python-scopes` | Documentation language, full-tree YAML lint, JavaScript syntax, shell scripts, container recipes, credential findings, and the declared Ruff scopes. |
| `graph` | `production-witness-contracts` | Check external witness verdicts, site selection and renewal rules without contacting production. |
| `graph` | `ingress-parity`, `observer-policy`, `tests-cluster` | Compare the three rendered entrance routes, verify observer access policy, and exercise the Kind cluster lifecycle. |
| `python-scopes` | `scripts-q000`, `deploy-i001` | Quotes and docstrings (Q000, D300), then import order (I001) and unused imports (F401). |
| `deploy-i001` and `scripts-q000` | `rustfs-return-types` | Public return types in the RustFS gateway, after the shared Python static gates. |
| `python-scopes`, `scripts-q000`, `deploy-i001` | `ownership` | Infrastructure contracts, source pointers, operational entrypoints, vendor boundaries and alert definitions. |
| `docker` | `image-cves` | Trivy scans [selected deployed images](../../ci/quality/image_cves.py) after their recipes pass. |
| `secrets` and `shell` | `workflow` | GitHub Actions security after credential hygiene and shell safety. |
| `ownership` and `shell` | `ansible` | Playbook safety. |
| `ownership` and `javascript` | `dependencies` | Dependency audit, including the JavaScript lockfile smoke check. |
| `ownership`, `docker`, `workflow`, `shell` | `tests-medium` | Integration tests after the contracts, images, delivery workflow and shell gates. |

`tests-fast` and `manifests` stay [outside this graph](../../ci/quality/local-checks.json). `make check` includes them. The cluster node exercises disposable Kind, not a production rollout.

### Parallel route and evidence lanes

`graph` is the only root. After it passes, `route-format` and `dns-baseline`
start independently alongside the existing first-wave checks. The following edges are fail-fast prerequisites, not artifact transfers.
The new jobs promote selected formerly local fast-suite fixtures; they never
probe production. Existing required nodes retain their trusted contracts.

```mermaid
flowchart LR
  graph --> format[route-format]
  graph --> dns[dns-baseline]
  format --> content[route-content]
  format --> services[route-services]
  content --> assembly[route-assembly]
  services --> assembly
  graph --> parity[ingress-parity] --> assembly
  graph --> witness[production-witness-contracts] --> health[route-health]
  dns --> health
  assembly --> survivor[survivor-evidence]
  health --> survivor --> freeze[reconciliation-evidence] --> decision[canary-decision]
```

Content and service owners render independently. Only their assembled bundle
needs both groups and the reviewed ingress mapping. Endpoint health decisions
use a separate DNS/probe lane: answering an endpoint is not proof of entrance
survival. Before accepting reconciliation evidence, check that the synthetic
survivor verdict rejects incomplete or ambiguous observations. Neither this
lane nor the original integration suite waits for unrelated scanners to finish.
The terminal canary tests require a rehearsal-only verdict even when all synthetic
evidence passes; they do not authorize deployment.

## From declaration to PR result

1. **Define** nodes, runner profiles, prerequisites, policies and report paths in [`qg.yaml`](../../qg.yaml). Each node invokes `make <node>`; its recipe lives in the [Makefile](../../Makefile). The check implementations, tool locks and lint policies live in [`ci/`](../../ci/README.md).
2. **Generate** with `make graph-generate`. Our adapter uses the compiler pinned in [`uv.lock`](../../uv.lock) and applies repository YAML formatting. Commit the resulting [manifest](../../.quality-graph/manifest.json) and generated workflows; do not edit them by hand.
3. **Execute** on [pull requests](../../.github/workflows/quality-graph.yml) and [pushes to `main`](../../.github/workflows/quality-graph-push.yml). For a failure, open the named job: `image-cves` writes findings to its log, while nodes with declared outputs also produce native JSON or JUnit reports.
4. **Publish** separately. The [publisher workflow](../../.github/workflows/quality-graph-publish.yml) handles initial requests, rerun starts and completed PR execution events from the default branch. It updates the aggregate check and dashboard for the verified PR head. If the dashboard lags, distinguish the execution run from the publisher run before rerunning a check.

## Where to start

- **Reproduce one job:** `uv sync --locked`, then `make <node>` (for example, `make ownership`). Check that node's `profile` in `qg.yaml` for its tools, history depth and runner requirements. The medium suite needs full Git history; the fast and medium CI suites use Linux network isolation.
- **Change a gate:** edit its owning recipe or policy. For a new scoped Python rule, add a [scope declaration](../../ci/quality/python-scopes/) and run `make python-scopes`. If the graph declaration changed, run `make graph-generate` and `make graph-validate`. Validation checks generated-file freshness, not whether the underlying checks pass.
- **Investigate a policy or exception:** read the [enforcement policy](strict-policy.md). For earlier integration decisions and results, use the [CI enablement record](ci-enablement.md) or [historical evidence](strict-status.md), not those records' old node lists.

## Public ingress: candidate versus deployed state

`ingress-parity` compares reviewed HOME SNI rules with the rendered NL and
Moscow charts using their Argo source values. Each managed hostname must reach
the shared TLS passthrough Service. A negative fixture drops the canonical
Syncthing name on NL. The node also checks the backend render and OIDC boundary.
`observer-policy` and `tests-cluster` replace the standalone PR workflows.

The five transitional production witnesses (route matrix, client isolation,
issued leaves, renewal and Syncthing browser) are inventoried by `graph`.
They are **not PR checks**. Keep the 105-route and three 35-route receipts
separate from candidate parity. A main push is not Argo rollout completion.
The pinned provider (0.2.26) has no general post-deployment or cron check
projection. Its scheduled publisher processes publication commands, not
production tests. Migrate those triggers before removing the witnesses;
never dispatch them with production authority from untrusted PR code.

Historical one-shot capture and rehearsal recipes are available at Git
revision `2c6749e90` under `.github/workflows/`; the standalone worker and
PostgreSQL rehearsals are not ingress regression gates. Reusable payload
and diagnostic code remains in `ci/quality` and `ci/rehearsal`.

### Migration of the five production witnesses

The provider limitation is tracked in [quality-graph#124](https://github.com/alchemmist/quality-graph/issues/124), downstream [#865](https://github.com/alchemmist/homelab/issues/865).
Do not treat `production-witness-contracts` as a live receipt. It exercises
verdicts with test data. Current live entry points keep their read-only token,
Ubuntu hosted isolation, bounded diagnostics, per-job timeouts and concurrent
survivor jobs. None needs Kubernetes access. The runner commands are now
independent of how a trusted execution is triggered:

| Live target | Command or stages | Receipt |
| --- | --- | --- |
| Advertised routes | `production_witness` observer, tls, resolver-tls; `ci/witness/routes.sh`; dns | Both TLS gates, 105 HTTPS, before/after and independent authoritative DNS. Failure of an earlier stage does not skip independent diagnostics. |
| Client isolation | `production_witness survivor` with `SURVIVOR` from the site matrix | Three separate disposable machines, 35 names each; never change server routes. |
| Issued leaves | `production_witness issued` with site and exact public digest inventory | Expected leaf **and** expected native route per host. |
| Renewal | `production_witness renewal` with explicit `REQUIRE_CHANGE` | Trusted same leaf on all sites, changed since baseline when required; scheduled run is strict. |
| Canonical browser | `production_witness browser` | Trusted OIDC redirects and anonymous REST denial, not an authenticated user session. |

When a supporting release exists, pin compiler and runtime together, declare
operational jobs in the root graph, generate the projection, verify an actual
post-reconciliation revision and scheduled receipt, and only then retire the
five trigger adapters and their inventory exceptions. Do not overload the
release flow, weaken the renewal gate or label a push as a deployment receipt.


### QG 0.2.26 recovery shell and reviewed bot render

The repository renderer binds the recovery job's required GitHub environment
with explicit parameter guards and braces its local shell variables before
formatting. The generated job keeps the upstream permissions, trigger,
conditional recovery and API calls. The shell gate also executes renderer
regressions; generated workflows must still be produced with `make graph-generate`.
This compatibility transformation is limited to the upstream 0.2.26 recovery block
and becomes unnecessary when upstream emits a policy-compliant script.

The native bot fixture's complete-render pin includes the reviewed main change
`aca8dc54b`: the standalone Telegram path witness moved from socrat-3 to socrat-2
and changed from Recreate to RollingUpdate with maxSurge 1/maxUnavailable 0.
Ingress paths, Service routing and application containers were unchanged relative
to the previously pinned source `32127f7c4`. The exact render pin was refreshed;
a negative fixture still rejects unreviewed witness placement drift.

## Stale CI runs

Quality Graph concurrency supersedes earlier runs on the same ref. [CI cleanup](../../.github/workflows/ci-cleanup.yml) also checks closed PRs and sweeps every 15 minutes or on manual dispatch. It cancels only obsolete PR executions and superseded `main` push executions. Publishers, releases, manual checks and operational workflows are excluded. If GitHub omits a PR link, cleanup requires matching same-repository branch history and preserves the current head of any open PR.
