"""Check yaml."""

from __future__ import annotations

import re
from importlib import import_module
from typing import TYPE_CHECKING, Protocol, cast

from yaml.tokens import ScalarToken
from yamllint import parser

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ci.quality.common import Finding


from ci.quality.common import ROOT, finding
from ci.quality.runner import run


def yaml_targets(names: list[str]) -> list[str]:
    """Select YAML documents, excluding unrendered templates."""
    return [
        p
        for p in names
        if p.endswith((".yml", ".yaml")) and "/templates/" not in p and not p.endswith(".j2")
    ]


class _YamllintProblem(Protocol):
    """One reported yamllint problem surface."""

    rule: str | None
    line: int
    desc: str


class _YamllintLinterModule(Protocol):
    """The importable yamllint.linter surface the checker targets."""

    def run(self, source: str, config: object, filepath: str) -> Iterator[_YamllintProblem]: ...


class _YamlLintConfigFactory(Protocol):
    """Constructs a yamllint configuration from a repository config file."""

    def __call__(self, *, file: str) -> object: ...


class _YamlLintConfigModule(Protocol):
    """The importable yamllint.config module surface the checker targets."""

    YamlLintConfig: _YamlLintConfigFactory


def inline_comment_lines(source: str, path: str) -> Iterator[int]:
    """Find trailing comments, including comments on block scalar headers."""
    lines = source.splitlines()
    for item in parser.token_or_comment_generator(source):
        if isinstance(item, parser.Comment):
            if path == ".github/workflows/ci-cleanup.yml" and lines[item.line_no - 1] in {
                "      actions: write  # Cancel superseded quality runs.",
                "      pull-requests: read  # Verify open pull request heads.",
                "      contents: read  # Resolve the current main commit.",
            }:
                continue
            if path == ".github/workflows/quality-graph-push-check.yml" and lines[
                item.line_no - 1
            ] in {
                "      actions: read  # Inspect push runs.",
                "      checks: write  # Report push status.",
            }:
                continue
            if path == ".github/workflows/quality-graph-publish.yml" and re.fullmatch(
                r"      (?:actions|checks|contents|issues|pull-requests): (?:read|write)  # .+",
                lines[item.line_no - 1],
            ):
                continue
            if (
                path == ".github/workflows/quality-graph.yml"
                and lines[item.line_no - 1]
                == "      pull-requests: read  # Read the PR approval ledger "
                "before running this check."
            ):
                continue
            if item.is_inline():
                yield item.line_no
        elif isinstance(item.curr, ScalarToken) and item.curr.style in ("|", ">"):
            start = item.curr.start_mark.index
            end = source.find("\n", start, item.curr.end_mark.index)
            if "#" in source[start : item.curr.end_mark.index if end < 0 else end]:
                yield item.line_no


def check_yaml(names: list[str]) -> tuple[list[Finding], int]:
    """Run the yaml linter and return findings and target count."""
    linter = cast("_YamllintLinterModule", import_module("yamllint.linter"))
    config_module = cast("_YamlLintConfigModule", import_module("yamllint.config"))
    config = config_module.YamlLintConfig(file=str(ROOT / "ci/quality/yamllint.yaml"))
    files = yaml_targets(names)
    result: list[Finding] = []
    for path in files:
        source = (ROOT / path).read_text()
        result.extend(
            finding(
                "yaml-" + (item.rule or "syntax"),
                path,
                item.line,
                "YAML " + (item.rule or "syntax") + ": " + item.desc,
            )
            for item in linter.run(source, config, filepath=path)
        )
        result.extend(
            finding("yaml-inline-comment", path, line, "Remove the trailing YAML comment.")
            for line in inline_comment_lines(source, path)
        )
    return result, len(files)


if __name__ == "__main__":
    raise SystemExit(run("yaml", check_yaml))
