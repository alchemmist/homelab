#!/usr/bin/env python3
"""Read-only, fail-closed PR handoff audit. Never posts, resolves, pushes or merges.

Run in trusted automation, not with a write credential inside a coding sandbox.
Requires gh authentication. Explicit reviewer/handler identities are mandatory.
"""

import argparse
import datetime
import json
import re
import subprocess
from typing import cast

QUERY = """query($owner:String!,$repo:String!,$number:Int!){repository(owner:$owner,name:$repo){
pullRequest(number:$number){url headRefOid state isDraft mergeable
commits(last:100){nodes{commit{oid}} pageInfo{hasPreviousPage}}
reviews(first:100){nodes{id author{login __typename} state body url
commit{oid}} pageInfo{hasNextPage}}
comments(first:100){nodes{id author{login __typename} body url} pageInfo{hasNextPage}}
reviewThreads(first:100){nodes{id isResolved comments(first:100){nodes{id
author{login __typename} body url} pageInfo{hasNextPage}}} pageInfo{hasNextPage}}
tip:commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100){nodes{__typename
... on CheckRun{name status conclusion detailsUrl}
... on StatusContext{context state targetUrl}} pageInfo{hasNextPage}}}}}}
}}}"""

COMMIT_SHA_PATTERN = "[0-9a-f]{40}"
MIN_REASON_CHARS = 40


def _map(value: object) -> dict[str, object]:
    """View an optional JSON object node as a dict without widening semantics."""
    return value if isinstance(value, dict) else {}


def _complete_connection(value: object, direction: str) -> bool:
    """Require explicit native end-of-pagination evidence, not falsy/missing metadata."""
    if not isinstance(value, dict):
        return False
    page = value.get("pageInfo")
    if not isinstance(value.get("nodes"), list) or not isinstance(page, dict):
        return False
    return (
        page.get(direction) is False
        and not page.get("hasNextPage")
        and not page.get("hasPreviousPage")
    )


def collect_protocol_evidence(
    comments: "list[dict[str, object]]", handlers: "set[object]"
) -> "dict[object, list[tuple[dict[str, object], dict[str, object]]]]":
    """Index protocol handoff records found in trusted handler replies."""
    evidence: dict[object, list[tuple[dict[str, object], dict[str, object]]]] = {}
    for reply in comments:
        if _map(reply.get("author")).get("login") not in handlers:
            continue
        body = reply.get("body", "")
        if not isinstance(body, str):
            reason = "Protocol reply body must be a string"
            raise TypeError(reason)
        for raw in re.findall(r"<!--\s*rtr:(\{.*?\})\s*-->", body, re.DOTALL):
            try:
                item = json.loads(raw)
                evidence.setdefault(item["comment"], []).append((item, reply))
            except (ValueError, KeyError, TypeError):
                pass
    return evidence


def remark_blockers(
    remarks: "list[dict[str, object]]",
    evidence: "dict[object, list[tuple[dict[str, object], dict[str, object]]]]",
    commits: "set[object]",
    repo_url: str,
    handlers: "set[object]",
    reviewers: "set[object]",
    threads: "list[dict[str, object]]",
    blockers: "list[str]",
) -> None:
    """Append a blocker for every bot remark lacking an evidenced disposition.

    Only protocol replies by the explicitly trusted handler
    are audit records.
    """
    for remark in remarks:
        author = _map(remark.get("author"))
        is_bot = author.get("__typename") == "Bot" or author.get("login") in reviewers
        if not is_bot or (
            author.get("login") in handlers and "<!-- rtr:" in str(remark.get("body", ""))
        ):
            continue
        valid = False
        for item, reply in evidence.get(remark["id"], []):
            if reply.get("id") == remark["id"]:
                continue
            if item.get("decision") == "fixed":
                sha = item.get("commit", "")
                reply_body = reply.get("body", "")
                valid |= bool(
                    isinstance(sha, str)
                    and re.fullmatch(COMMIT_SHA_PATTERN, sha)
                    and sha in commits
                    and isinstance(reply_body, str)
                    and repo_url + "/commit/" + sha in reply_body
                )
            elif item.get("decision") == "irrelevant":
                reason = item.get("reason")
                valid |= isinstance(reason, str) and len(reason.strip()) >= MIN_REASON_CHARS
        if not valid:
            blockers.append("Missing evidenced disposition: " + str(remark["id"]))
    for thread in threads:
        bot_thread = any(
            _map(c.get("author")).get("__typename") == "Bot"
            or _map(c.get("author")).get("login") in reviewers
            for c in cast("list[dict[str, object]]", _map(thread.get("comments")).get("nodes", []))
        )
        if bot_thread and not thread.get("isResolved"):
            blockers.append("Unresolved bot thread: " + str(thread["id"]))


def base_blockers(
    pr: "dict[str, object]", reviewers: "set[object]", handlers: "set[object]"
) -> "list[str]":
    """Collect the non-CI readiness blockers for a pull request."""
    blockers: list[str] = []
    if pr.get("state") != "OPEN":
        blockers.append("PR is not open")
    head = pr.get("headRefOid")
    if not isinstance(head, str) or not re.fullmatch(COMMIT_SHA_PATTERN, head):
        blockers.append("Missing or invalid current head identity")
    if not reviewers or not handlers:
        blockers.append("Required reviewer and trusted handler identities must be configured")
    if pr.get("mergeable") != "MERGEABLE":
        blockers.append("PR conflicts or mergeability unknown")
    if pr.get("isDraft"):
        blockers.append("PR is still draft")
    return blockers


def ci_blockers(checks: object, blockers: "list[str]") -> None:
    """Append a blocker for every CI context that is not a successful completed run."""
    check_rows = _map(checks)
    if not check_rows.get("nodes"):
        blockers.append("No remote CI evidence")
    for check in cast("list[object]", check_rows.get("nodes", [])):
        record = _map(check)
        ok = (
            record.get("__typename") == "CheckRun"
            and record.get("status") == "COMPLETED"
            and record.get("conclusion") == "SUCCESS"
        ) or (record.get("__typename") == "StatusContext" and record.get("state") == "SUCCESS")
        if not ok:
            blockers.append("CI not green: " + str(record.get("name") or record.get("context")))


def assess(
    pr: "dict[str, object]", reviewers: "set[object]", handlers: "set[object]"
) -> "dict[str, object]":
    """Audit a PR snapshot against the reviewed handoff rules.

    Review summaries are remarks too; general PR replies can
    account for them.
    """
    blockers = base_blockers(pr, reviewers, handlers)
    checks = _map(pr.get("statusCheckRollup")).get("contexts", {})
    ci_blockers(checks, blockers)
    sections = [
        (pr.get(k, {}), "hasNextPage") for k in ("reviews", "comments", "reviewThreads")
    ] + [(pr.get("commits", {}), "hasPreviousPage"), (checks, "hasNextPage")]
    threads = cast("list[dict[str, object]]", _map(pr.get("reviewThreads")).get("nodes", []))
    sections += [(t.get("comments", {}), "hasNextPage") for t in threads]
    if not all(_complete_connection(section, direction) for section, direction in sections):
        blockers.append("Incomplete pagination; cannot authorize handoff")
    reviews = cast("list[dict[str, object]]", _map(pr.get("reviews")).get("nodes", []))
    observed_bots = {
        _map(r.get("author")).get("login")
        for r in reviews
        if _map(r.get("author")).get("__typename") == "Bot"
    }
    for actor in set(reviewers) | (observed_bots - {None}):
        current = [
            r
            for r in reviews
            if _map(r.get("author")).get("login") == actor
            and _map(r.get("commit")).get("oid") == pr.get("headRefOid")
        ]
        if not current or current[-1].get("state") not in ("APPROVED", "COMMENTED"):
            blockers.append("Bot review incomplete on current head: " + str(actor))
    if any(r.get("state") == "PENDING" for r in reviews):
        blockers.append("Pending review")
    general = cast("list[dict[str, object]]", _map(pr.get("comments")).get("nodes", []))
    comments = general + [
        c
        for t in threads
        for c in cast("list[dict[str, object]]", _map(t.get("comments")).get("nodes", []))
    ]
    remarks = comments + [r for r in reviews if r.get("body")]
    commits = {
        cast("dict[str, object]", n["commit"])["oid"]
        for n in cast("list[dict[str, object]]", _map(pr.get("commits")).get("nodes", []))
    }
    url = pr.get("url", "")
    repo_url = url.split("/pull/")[0] if isinstance(url, str) else ""
    evidence = collect_protocol_evidence(comments, handlers)
    remark_blockers(remarks, evidence, commits, repo_url, handlers, reviewers, threads, blockers)
    return {
        "ready_to_review": not blockers,
        "head": pr.get("headRefOid"),
        "state": pr.get("state"),
        "url": pr.get("url"),
        "blockers": blockers,
    }


def fetch(repo: str, number: int) -> "dict[str, object]":
    """Fetch one complete GraphQL snapshot of the pull request."""
    owner, name = repo.split("/")
    out = subprocess.check_output(
        [
            "gh",
            "api",
            "graphql",
            "-f",
            "query=" + QUERY,
            "-f",
            "owner=" + owner,
            "-f",
            "repo=" + name,
            "-F",
            "number=" + str(number),
        ],
        text=True,
    )
    response = json.loads(out)
    if response.get("errors"):
        msg = "GitHub GraphQL returned errors"
        raise RuntimeError(msg)
    repository = _map(response["data"]["repository"])
    pr = cast("dict[str, object]", repository["pullRequest"])
    tip_nodes = cast("list[dict[str, object]]", _map(pr.get("tip", {})).get("nodes", [{}]))
    pr["statusCheckRollup"] = _map(tip_nodes[-1].get("commit", {})).get("statusCheckRollup")
    return pr


_HANDOFF_SNAPSHOT_COUNT = 2


def _error_report(error_name: str) -> int:
    """Emit the existing sanitized CLI failure schema, never exception payloads."""
    print(json.dumps({"ready_to_review": False, "error": error_name}))
    return 2


def main() -> int:
    """Run the read-only handoff audit and report the sanitized verdict."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="alchemmist/monori")
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--reviewer", action="append", default=[])
    parser.add_argument("--handler", action="append", default=[])
    args = parser.parse_args()
    try:
        report: object = None
        for _ in range(_HANDOFF_SNAPSHOT_COUNT):
            snapshot = fetch(args.repo, args.pr)
            if report is not None and snapshot["headRefOid"] != _map(report).get("head"):
                _map(report)["ready_to_review"] = False
                cast("list[str]", _map(report)["blockers"]).append("Head changed during audit")
                break
            fresh_report = assess(snapshot, set(args.reviewer), set(args.handler))
            if report is not None and fresh_report != report:
                fresh_report["ready_to_review"] = False
                cast("list[str]", fresh_report["blockers"]).append("PR state changed during audit")
            report = fresh_report
        if report is None:
            return _error_report("RuntimeError")
        verdict = _map(report)
        verdict["checked_at"] = datetime.datetime.now(datetime.UTC).isoformat()
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
        return 0 if verdict["ready_to_review"] else 1
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        IndexError,
    ) as exc:
        return _error_report(type(exc).__name__)


if __name__ == "__main__":
    raise SystemExit(main())
