"""One durable Monori sweep at a time; polling never executes free-form issue text."""

import json
import re
import time
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, cast
from urllib.error import HTTPError
from urllib.request import build_opener

if TYPE_CHECKING:
    from charts.openhands.files.steward import publisher as pub
    from charts.openhands.files.steward import release_bridge as b
else:
    import publisher as pub
    import release_bridge as b

type Doc = dict[str, object]
MAX_SCORE = 100
COMMENT_PAGE = 100
START_MINUTES = 5
HEARTBEAT_LIMIT = 3600

ISSUE = "issues/851"
BASE = "https://rustfs.socrat.alchemmist.xyz/public/monori/mutation/"
MARKER = r"<!-- mutation851 (\{.*\}) -->"


def journal() -> Doc:
    """Read the issue marker and validate its owner and sweep identity."""
    row = b.api(ISSUE)
    b.check(
        row["state"] == "open"
        and pub.one(row, "user")["login"] == "alchemmist"
        and pub.text(row["title"]).startswith("Full mutation sweeps:")
    )
    match = re.search(MARKER, pub.text(row["body"]))
    if not match:
        b.check("Automation setup is pending." in pub.text(row["body"]))
        return {"phase": "idle"}
    state = b.doc(json.loads(match[1]))
    b.check(
        re.fullmatch("[a-f0-9]{40}", pub.text(state["sha"]))
        and type(state["run"]) is int
        and state["mutation"] is True
    )
    return state


def save(s: Doc) -> None:
    """Persist the current sweep checkpoint in the issue body."""
    body = "Full mutation sweeps on main. Keep open. Reporting only.\n\n"
    body += f"Cycle {s['run']} · `{s['sha']}` · **{s['phase']}**"
    b.api(
        ISSUE,
        {"body": body + "\n\n<!-- mutation851 " + json.dumps(s) + " -->"},
        "PATCH",
    )


def root(s: Doc) -> str:
    """Return the report prefix for this sweep."""
    return f"{BASE}{s['run']}-{s['sha']}/"


def fetch(s: Doc, file: str) -> Doc | None:
    """Read a bounded JSON report if published."""
    try:
        with build_opener(b.NoRedirect).open(root(s) + file, timeout=10) as r:
            return b.doc(json.loads(r.read(4096)))
    except HTTPError as e:
        if e.code == HTTPStatus.NOT_FOUND:
            return None
        raise


def announce(s: Doc, summary: Doc) -> None:
    """Publish the summary once and save the next phase."""
    body = (
        f"### Mutation sweep {s['run']} · "
        f"`{s['sha']}`\n\n|Scope|Score|Findings|Reports|\n|---|---:|---:|---|\n"
    )
    total = 0
    for scope in ["front", "back"]:
        stat = b.doc(summary[scope])
        b.check(
            type(stat["count"]) is int
            and stat["count"] >= 0
            and 0 <= cast("float", stat["score"]) <= MAX_SCORE
        )
        total += pub.count(stat["count"])
        link = root(s) + scope
        body += (
            f"|{scope}|{stat['score']}%|{stat['count']}|[HTML]({link}.html) · "
            f"[JSON]({link}.json)|\n"
        )
    rows = b.rows(b.api(ISSUE + "/comments?per_page=100&since=" + str(s["started"])))
    old = [
        r
        for r in rows
        if pub.one(r, "user")["login"] == "alchemmist"
        and pub.text(r["body"]).strip() == body.strip()
    ]
    b.check(len(rows) < COMMENT_PAGE and len(old) <= 1)
    row = old[0] if old else b.api(ISSUE + "/comments", {"body": body})
    save(
        dict(
            s,
            phase="complete",
            comment=row["id"],
            published=row["created_at"],
            total=total,
        )
    )


def control(path: str, data: Doc) -> Doc:
    """Dispatch a health check or scheduled tick."""
    s = journal()
    if path == "/mutation/health":
        return {"healthy": True, "phase": s["phase"]}
    b.check(path == "/mutation/tick" and data == {})
    return _tick(s)


def _resting(s: Doc, now: datetime) -> bool:
    """Allow a full day after publication, measured at the scheduled slot."""
    if s["phase"] != "complete":
        return False
    published = s.get("published")
    if published is None:
        published = b.api(f"issues/comments/{pub.count(s['comment'])}")["created_at"]
    slot = now.replace(minute=0, second=0, microsecond=0)
    return slot < datetime.fromisoformat(pub.text(published)) + timedelta(days=1)


def _tick(s: Doc) -> Doc:
    now = datetime.now(UTC)
    day = now + timedelta(hours=3)
    run = int(day.strftime("%Y%m%d"))
    phase = s["phase"]
    if phase in ("idle", "complete"):
        if day.hour == 1 and day.minute < START_MINUTES and pub.count(s.get("run", 0)) < run:
            if _resting(s, now):
                return {"idle": True}
            sha = pub.one(b.api("git/ref/heads/main"), "object")["sha"]
            save(
                {
                    "mutation": True,
                    "run": run,
                    "phase": "sweep",
                    "sha": sha,
                    "started": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
    elif phase == "sweep":
        _poll_reports(s)
    else:
        msg = "Unknown phase"
        raise ValueError(msg)
    return {"idle": True}


def _poll_reports(s: Doc) -> None:
    summary = fetch(s, "summary.json")
    if summary:
        announce(s, summary)
    else:
        heartbeat = fetch(s, "heartbeat.json")
        last = (
            cast("float", heartbeat["time"])
            if heartbeat
            else datetime.fromisoformat(pub.text(s["started"])).timestamp()
        )
        b.check(time.time() - last < HEARTBEAT_LIMIT)
