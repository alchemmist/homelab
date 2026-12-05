# Quality Graph in Socrat

**[Quality Graph → quality-graph.xyz](https://quality-graph.xyz/)** is the upstream reference. This page describes our graph: what it checks, where the results appear and which file to change.

## What runs here

Our [graph declaration](../../qg.yaml) defines the blocking nodes. Read `needs` as a prerequisite, not a suggested order. Independent static checks start alongside `graph`; consumers join the relevant branches, the same shape as the monori review flow and the lazy-tmux packaging gate.

| Prerequisite | Nodes | What they check |
| --- | --- | --- |
| None | `graph` | Generated workflows and manifest match their sources; repository contracts, strict policy and selected Python checks pass. |
| None | `docs-language`, `yaml`, `javascript`, `shell`, `docker`, `secrets`, `python-scopes` | Documentation language, full-tree YAML lint, JavaScript syntax, shell scripts, container recipes, credential findings, and the declared Ruff scopes. |
| `graph` and `yaml` | `ownership`, `public-https`, `observer-policy` | Separate consumers of structured infrastructure, catalog and access-policy inputs. An unrelated style failure no longer stalls ownership. |
| `public-https` | `ingress-parity`, `production-witness-contracts` | Validate catalog coverage before exercising its rendered routes and offline observer verdicts; neither consumer waits for the other. |
| `observer-policy` and `docker` | `tests-cluster` | Gate the disposable Kind runtime (including real application-reader RBAC) on static access policy and container checks, not public ingress or the integration suite. |
| `python-scopes` | `scripts-q000`, `deploy-i001`, `rustfs-return-types` | Independent Python rule families; return annotations do not consume import or quote findings. |
| `docker` | `image-cves` | Scan selected deployed images independently of the cluster lifecycle. |
| `secrets` and `shell` | `workflow` | Delivery security after credential hygiene and shell safety. |
| `ownership` and `shell` | `ansible` | Playbook safety after structure and script checks. |
| `ownership` and `javascript` | `dependencies` | Dependency audit including lockfile smoke. |
| `ownership`, `docker`, `workflow` | `tests-medium` | Start the longest suite as soon as these gates pass; shell is already an ancestor via workflow. |

These are fail-fast scheduling decisions, not artifact transfers. In [the reference PR
run](https://github.com/alchemmist/homelab/actions/runs/47452052058), integration took
181 seconds; waiting for Python style before ownership delayed that branch without
validating its inputs. Conversely, the 65-second disposable cluster used to start even
if access-policy checks failed. The new graph prioritizes those two paths without a
global lint barrier. Hosted runner queues may dominate any wall-clock improvement.

`tests-fast`, `manifests` and the full `python` audit stay [outside this graph](../../ci/quality/local-checks.json).
`make check` includes them. A green PR certifies the disposable Kind tests, not a production rollout.

## From declaration to PR result

1. **Define** nodes, runner profiles, prerequisites, policies and report paths in [`qg.yaml`](../../qg.yaml). Each node invokes `make <node>`; its recipe lives in the [Makefile](../../Makefile). The check implementations, tool locks and lint policies live in [`ci/`](../../ci/README.md).
2. **Generate** with `make graph-generate`. Our adapter uses the compiler pinned in [`uv.lock`](../../uv.lock) and applies repository YAML formatting. Commit the resulting [manifest](../../.quality-graph/manifest.json) and generated workflows; do not edit them by hand.
3. **Execute** on [pull requests](../../.github/workflows/quality-graph.yml) and [pushes to `main`](../../.github/workflows/quality-graph-push.yml). For a failure, open the named job: `image-cves` writes findings to its log, while nodes with declared outputs also produce native JSON or JUnit reports.
4. **Publish** separately. The [publisher workflow](../../.github/workflows/quality-graph-publish.yml) handles requested and completed PR execution events from the default branch. It updates the aggregate check and dashboard for the verified PR head. If the dashboard lags, distinguish the execution run from the publisher run before rerunning a check.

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
The pinned provider (0.2.5) has no general post-deployment or cron check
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
