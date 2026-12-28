"""Exercise the project's document-marker policy through its YAML gate."""

from pathlib import Path

import pytest

from ci.quality.check_yaml import check_yaml, inline_comment_lines


@pytest.mark.parametrize(
    "stream",
    ["key: value\n", "---\nkey: value\n...\n", "key: first\n---\nkey: second\n"],
)
def test_optional_stream_markers(tmp_path: Path, stream: str) -> None:
    """Both framing styles and an explicitly separated stream pass lint."""
    path = tmp_path / "stream.yaml"
    path.write_text(stream)
    assert check_yaml([str(path)]) == ([], 1)


def test_new_document_after_explicit_end_requires_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit end makes the intended boundary unambiguous to the parser."""
    path = tmp_path / "stream.yaml"
    path.write_text("first: value\n...\nsecond: value\n")
    monkeypatch.setattr("ci.quality.common.ROOT", tmp_path)
    findings, targets = check_yaml([str(path)])
    assert targets == 1
    assert [finding["ruleId"] for finding in findings] == ["yaml-syntax"]


def test_trailing_comments_are_not_scalar_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject trailing comments but not hash characters in scalar values."""
    path = tmp_path / "sample.yaml"
    path.write_text(
        "# heading\n"
        "value: plain#text  # trailing\n"
        'quoted: "# value"\n'
        "body: |-  # trailing\n"
        "  # literal data\n"
    )
    monkeypatch.setattr("ci.quality.common.ROOT", tmp_path)
    findings, _ = check_yaml([str(path)])
    assert [
        item["location"]["startLine"]
        for item in findings
        if item["ruleId"] == "yaml-inline-comment"
    ] == [2, 4]


def test_publisher_permission_documentation_has_a_narrow_exception() -> None:
    """Keep generated permission explanations required by zizmor, not unrelated comments."""
    source = "permissions:\n      checks: write  # Document the grant.\nkey: value  # prose\n"
    assert list(inline_comment_lines(source, ".github/workflows/quality-graph-publish.yml")) == [3]
    assert list(inline_comment_lines(source, "other.yml")) == [2, 3]


def test_cleanup_requires_precise_permission_documentation() -> None:
    """Only the documented cleanup permission can carry the required inline rationale."""
    path = ".github/workflows/ci-cleanup.yml"
    line = "permissions:\n      actions: write  # Cancel superseded quality runs.\n"
    assert not list(inline_comment_lines(line, path))
    assert list(inline_comment_lines(line, "other.yml")) == [2]
    assert list(inline_comment_lines(line.replace("actions", "contents"), path)) == [2]
    assert list(inline_comment_lines(line.replace("Cancel", "Ignore"), path)) == [2]
