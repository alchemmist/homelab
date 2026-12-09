"""Credential-free GitHub REST reader for one public repo; MCP SDK from Canvas image."""

import json
from typing import cast, override
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("monori-github-read")
RESPONSE_LIMIT_BYTES = 2_000_000
MAX_GITHUB_ID = 1_000_000_000
ISSUE_BODY_EXCERPT_MAX = 3500
PATCH_EXCERPT_MAX = 800


class NoRedirect(HTTPRedirectHandler):
    """HTTP redirect handler that disables redirects."""

    @override
    def redirect_request(
        self,
        req: Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> Request | None:
        """Refuse every redirect so an unexpected origin cannot be followed.

        The override keeps the reviewed urllib signature; none of
        it is consulted.
        """
        del req, fp, code, msg, headers, newurl
        return None


def read(path: str) -> tuple[dict[str, object], bool]:
    """Fetch one bounded GitHub API path and report whether more pages follow."""
    req = Request(
        "https://api.github.com/repos/alchemmist/monori/" + path,
        headers={
            "User-Agent": "socrat-monori-review",
            "Accept": "application/vnd.github+json",
        },
    )
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=12) as r:
        b = r.read(RESPONSE_LIMIT_BYTES + 1)
        if len(b) > RESPONSE_LIMIT_BYTES:
            msg = "Response too large; not complete"
            raise ValueError(msg)
        return json.loads(b), 'rel="next"' in r.headers.get("Link", "")


def positive(n: object) -> int:
    """Require a bounded positive GitHub ID or page number."""
    if type(n) is not int or not 1 <= n <= MAX_GITHUB_ID:
        msg = "Positive ID/page required"
        raise ValueError(msg)
    return n


@mcp.tool()
def issue(number: int) -> dict[str, object]:
    """Read a Monori issue, returning a bounded excerpt."""
    x, _ = read(f"issues/{positive(number)}")
    body = cast("str", x.get("body") or "")
    return {
        "number": x["number"],
        "title": x["title"],
        "state": x["state"],
        "comments": x["comments"],
        "body": body[:ISSUE_BODY_EXCERPT_MAX],
        "truncated": len(body) > ISSUE_BODY_EXCERPT_MAX,
    }


@mcp.tool()
def pr(number: int, section: str = "summary", page: int = 1) -> dict[str, object]:
    """Read a Monori PR section in bounded pages of five.

    Sections are summary, files, reviews, comments, checks or statuses.
    The result is an excerpt, never a readiness verdict.
    """
    n = positive(number)
    pg = positive(page)
    base = f"pulls/{n}"
    x, _ = read(base)
    head = cast("dict[str, object]", x["head"])
    sha = head["sha"]
    if section == "summary":
        base_branch = cast("dict[str, object]", x["base"])
        return {
            "number": n,
            "title": x["title"],
            "state": x["state"],
            "draft": x["draft"],
            "merged": x["merged"],
            "head": sha,
            "base": base_branch["ref"],
        }
    paths = {
        "files": base + "/files",
        "reviews": base + "/reviews",
        "comments": base + "/comments",
        "checks": f"commits/{sha}/check-runs",
        "statuses": f"commits/{sha}/statuses",
    }
    if section not in paths:
        msg = "Unknown read section"
        raise ValueError(msg)
    data, more = read(paths[section] + f"?per_page=5&page={pg}")
    listed = cast(
        "list[dict[str, object]]",
        data["check_runs"] if section == "checks" else data,
    )
    rows: list[dict[str, object]] = []
    for item in listed:
        fields = (
            "id",
            "filename",
            "path",
            "status",
            "state",
            "conclusion",
            "name",
            "context",
            "commit_id",
            "line",
            "in_reply_to_id",
            "additions",
            "deletions",
        )
        row: dict[str, object] = {k: item[k] for k in fields if k in item}
        author = cast("dict[str, object]", item.get("user") or {})
        row["author"] = author.get("login")
        raw_text = item.get("patch") if section == "files" else item.get("body")
        text = cast("str", raw_text) if raw_text else ""
        row.update(excerpt=text[:PATCH_EXCERPT_MAX], truncated=len(text) > PATCH_EXCERPT_MAX)
        rows.append(row)
    return {"head": sha, "page": pg, "more": more, "items": rows}


if __name__ == "__main__":
    mcp.run()
