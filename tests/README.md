# Test suites

Put a new `test_*.py` module in the directory for its execution environment.
There is no registration step. The Make targets retain the CI environment and JUnit reports.

| Directory | Run | Intended use |
| --- | --- | --- |
| `fast/` | `make tests-fast` | Quick offline regressions |
| `medium/` | `make tests-medium` | Heavier offline checks, including rendering and local tools |
| `cluster/` | `make tests-cluster` | Integration with a disposable Kubernetes cluster |

Do not collect the entire `tests/` tree: some legacy modules outside these directories
have not been reviewed for dependencies or side effects. Their first line records the
reason they are not scheduled. Review and move one into a suite before enabling it.
Fixtures and helper modules need not move with their consumers. Live production probes
are not a test tier.
