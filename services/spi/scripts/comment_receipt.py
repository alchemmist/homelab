"""Project one privately selected GitHub REST primary comment without network access."""

import json
from typing import TYPE_CHECKING

from services.spi.scripts.publication_audit import KEY, Receipt, _unique_fields

if TYPE_CHECKING:
    from services.spi.backend.evidence_bundle import trusted_comment
else:
    from evidence_bundle import trusted_comment

BASE = "https://api.github.com/repos/alchemmist/homelab/issues"
PREFIX = "socrat-spi:"


def _primary(body: object) -> str:
    if not isinstance(body, str) or body.count(PREFIX) != 1:
        raise ValueError
    for line in body.replace("\r\n", "\n").split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            raise ValueError
        if PREFIX in line:
            key = line.removeprefix("<!-- socrat-spi:").removesuffix(" -->")
            if KEY.fullmatch(key) and line == f"<!-- socrat-spi:{key} -->":
                return key
    raise ValueError


def _trusted(row: dict[str, object]) -> bool:
    user = row.get("user")
    app = row.get("performed_via_github_app")
    if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0:
        return False
    if app is not None and (
        not isinstance(app, dict) or type(app.get("id")) is not int or app["id"] <= 0
    ):
        return False
    return trusted_comment(row)


def _project(raw: str, original_issue: int) -> Receipt:
    row = json.loads(raw, object_pairs_hook=_unique_fields)
    if not isinstance(row, dict):
        raise TypeError
    number = row.get("id")
    if (
        type(original_issue) is not int
        or original_issue <= 0
        or type(number) is not int
        or number <= 0
        or row.get("url") != f"{BASE}/comments/{number}"
        or row.get("issue_url") != f"{BASE}/{original_issue}"
        or not _trusted(row)
    ):
        raise ValueError
    return Receipt(_primary(row.get("body")), original_issue, "comment", number)


def project_comment(raw: str, original_issue: int) -> Receipt:
    """Require a trusted candidate bound to the exact original issue and REST object ID."""
    try:
        return _project(raw, original_issue)
    except (TypeError, ValueError, RecursionError):
        message = "INVALID_COMMENT_PROJECTION"
        raise ValueError(message) from None
