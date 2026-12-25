"""YAML worker diagnostics."""

from collections.abc import Iterator

from yamllint.config import YamlLintConfig

class LintProblem:
    line: int
    column: int
    rule: str | None

def run(input: str, conf: YamlLintConfig, *, filepath: str) -> Iterator[LintProblem]: ...
