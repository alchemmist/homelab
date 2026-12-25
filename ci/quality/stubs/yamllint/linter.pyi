"""YAML lint findings consumed by the blob checker."""

from collections.abc import Iterator

from .config import YamlLintConfig


class LintProblem:
    """One finding and its source location."""

    line: int
    column: int
    rule: str | None


def run(input: str, conf: YamlLintConfig, *, filepath: str) -> Iterator[LintProblem]: ...
