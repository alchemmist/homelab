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
