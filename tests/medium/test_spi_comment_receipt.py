"""Offline GitHub REST candidate fixtures; no real markers or comment bodies."""

import json
from pathlib import Path

import pytest

from services.spi.scripts.publication_audit import Job, Receipt, audit

KEY = "a" * 64
MARKER = f"<!-- socrat-spi:{KEY} -->"
BASE = "https://api.github.com/repos/alchemmist/homelab/issues"
ROW = {
    "user": {"type": "Bot", "id": 123},
    "performed_via_github_app": {"id": 456},
    "id": 789,
    "url": f"{BASE}/comments/789",
    "issue_url": f"{BASE}/17",
    "body": f"private\r\n{MARKER}\r\nprivate",
}


@pytest.fixture(autouse=True)
def _backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "services/spi/backend"))
    monkeypatch.setenv("GITHUB_APP_ID", "456")
    monkeypatch.setenv("GITHUB_BOT_USER_ID", "123")


def test_original_receipt_and_bot_fallback() -> None:
    from services.spi.scripts.comment_receipt import project_comment

    receipt = project_comment(json.dumps(ROW), 17)
    assert receipt == Receipt(KEY, 17, "comment", 789)
    assert project_comment(json.dumps({**ROW, "performed_via_github_app": None}), 17) == receipt
    assert audit([Job(KEY, "complete", 4, 50)], [receipt])[0].outcome == "target_conflict"
    with pytest.raises(ValueError, match="INVALID_COMMENT_PROJECTION"):
        project_comment(json.dumps(ROW), 50)


@pytest.mark.parametrize(
    "change",
    [
        {"user": {"type": "User", "id": 123}},
        {"performed_via_github_app": {"id": 999}},
        {"performed_via_github_app": {}},
        {"performed_via_github_app": {"id": 456.0}},
        {"id": True},
        {"issue_url": "https://api.github.com/repos/other/repo/issues/17"},
        {"url": f"{BASE}/comments/788"},
        {"body": f"> {MARKER}"},
        {"body": f"```text\n{MARKER}\n```"},
        {"body": f"   ~~~\n{MARKER}\n~~~"},
        {"body": f"{MARKER}\n{MARKER}"},
        {"body": f"<!-- socrat-spi-evidence-index:{KEY}:part -->"},
        {"body": f"{MARKER} private"},
        {"body": None},
    ],
)
def test_reject_ambiguous_candidate(change: dict[str, object]) -> None:
    from services.spi.scripts.comment_receipt import project_comment

    with pytest.raises(ValueError, match=r"^INVALID_COMMENT_PROJECTION$"):
        project_comment(json.dumps({**ROW, **change}), 17)


def test_duplicate_nested_identity_cannot_be_normalized_away() -> None:
    from services.spi.scripts.comment_receipt import project_comment

    raw = json.dumps(ROW).replace('"id": 456', '"id": 999, "id": 456')
    with pytest.raises(ValueError, match=r"^INVALID_COMMENT_PROJECTION$"):
        project_comment(raw, 17)
