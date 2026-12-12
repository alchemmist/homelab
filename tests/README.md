# Test suites

Put a new `test_*.py` module in the directory for its execution environment.
There is no registration step. The Make targets retain the CI environment and JUnit reports.

| Directory | Run | Intended use |
| --- | --- | --- |
| `fast/` | `make tests-fast` | Quick offline regressions |
| `medium/` | `make tests-medium` | Heavier offline checks, including rendering and local tools |
| `cluster/` | `make tests-cluster` | Integration with a disposable Kubernetes cluster |
| `integration/<topic>/` | `python -m pytest tests/integration/<topic>/` | Explicit cross-component checks, outside the default suites |

Do not collect the entire `tests/` tree. Check prerequisites before running a
specific integration package. Some tests compare deployment manifests, pinned
versions and application sources across components; a mismatch is a failing
contract, not a reason to skip the assertion. Live production probes are not a
test tier.

`cluster/` needs `kind` and `kubectl` on `PATH` (see
`ci.quality.install_tools`) plus a reachable local container provider. With a
rootless Podman machine the provider VM must allow container cgroups
(`systemd` property `Delegate=yes` for the user service); the fixture itself
never calls a provider CLI directly. The suite never touches an operator
kubeconfig and always removes exactly the disposable cluster it created.

## Layout

Keep the root limited to this guide and the package initializer. Group related
modules in topic packages inside their execution suite.

- `support/` contains shared Python helpers and smoke runners, not collected tests.
- `fixtures/` holds shared input data.
- `prometheus/` holds Prometheus rule test cases (`*.test.yml`).
