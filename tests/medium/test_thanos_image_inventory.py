"""Exercise the local image report with synthetic CRI responses only."""

import json
import socket
import subprocess
import sys
from unittest.mock import patch

import pytest

from scripts.thanos_migration import image_inventory as report


def digest(letter: str) -> str:
    return "sha256:" + letter * 64


def images() -> bytes:
    rows = [
        {
            "id": digest(key),
            "size": str(size),
            "pinned": key == "c",
            "repoDigests": ["private@" + digest("f")] if key == "b" else [],
        }
        for size, key in enumerate("abcde", 1)
    ]
    del rows[-1]["pinned"]
    return json.dumps({"images": rows}).encode()


def containers() -> bytes:
    return json.dumps(
        {
            "containers": [
                {"id": "one", "imageId": digest("a")},
                {"id": "two", "imageRef": "private@" + digest("f"), "state": "CONTAINER_EXITED"},
            ]
        }
    ).encode()


def test_read_only_cri_report() -> None:
    with patch.object(
        subprocess,
        "check_output",
        side_effect=[images(), containers(), containers(), images()],
    ) as run:
        result = report.audit()
    assert result["referenced_images"] == 2
    assert result["unreferenced_unpinned_images"] == 1
    assert result["unreferenced_unpinned_nominal_bytes"] == 4
    assert [call.args[0] for call in run.call_args_list] == [
        [*report.PREFIX, *args, "-o", "json"]
        for args in [("images",), ("ps", "-a"), ("ps", "-a"), ("images",)]
    ]


@pytest.mark.parametrize(
    "bad",
    [
        b"private",
        b'{"containers":[]}',
        containers().replace(b"one", b"new"),
        containers().replace(b"a" * 64, b"e" * 64),
    ],
)
def test_incomplete_or_changing_inventory_is_redacted(
    bad: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    with (
        patch.object(socket, "gethostname", return_value="socrat-1"),
        patch.object(sys, "argv", ["audit"]),
        patch.object(
            subprocess, "check_output", side_effect=[images(), containers(), bad, images()]
        ),
    ):
        assert report.main() == 1
    out = capsys.readouterr()
    assert not out.out and out.err.strip() == report.INVALID
