"""Exercise the project's document-marker policy through its YAML gate."""

from pathlib import Path

import pytest

from ci.quality.check_yaml import check_yaml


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
