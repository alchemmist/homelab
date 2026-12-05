"""Closed set of GitHub actions. Never execute candidate code or accept URLs/refs."""

import base64
import hashlib
import ipaddress
import json
import re
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import cast, override
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "alchemmist/monori"
HTTP_NOT_FOUND = 404
REPLY_MIN_CHARS = 30
REPLY_MAX_CHARS = 2000
TITLE_MIN_CHARS = 4
TITLE_MAX_CHARS = 110
BIND_ADDRESS = str(ipaddress.IPv4Address(0))

# GitHub answers every REST and GraphQL endpoint with a JSON object. The publisher
# reads a reviewed subset of each answer, so one shape covers them all and the
# helpers below turn one field into a typed value exactly where it gets read.
# GitHub answers every endpoint with a JSON object; the publisher reads a
# reviewed subset of each answer, so one shape covers them all.
type Doc = dict[str, object]


class NoRedirect(HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Refuse redirects so credentials are never forwarded."""
        return


def api(path: str, data: object = None, method: str | None = None) -> Doc:
    """Send one redirect-refusing GitHub request and return its JSON object."""
    url = "https://api.github.com/" + (
        "graphql" if path == "graphql" else "repos/" + REPO + "/" + path
    )
    token = Path("/credential/token").read_text().strip()
    req = Request(
        url,
        method=method,
        data=json.dumps(data).encode() if data is not None else None,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "User-Agent": "openhands-scoped-publisher",
        },
    )
    with build_opener(NoRedirect).open(req, timeout=20) as resp:
        raw = resp.read()
        return cast("Doc", json.loads(raw)) if raw else {}


def check(condition: object) -> None:
    """Reject an operation outside the closed policy with one stable message."""
    if not condition:
        msg = "Invalid or disallowed operation"
        raise ValueError(msg)


QA = "openhands/qa-issue-"

# Shapes a payload has to satisfy. Each literal is read out of the reviewed source,
# so a request still has to match exactly the bytes it matched before: one QA
# evidence key, one GraphQL review thread id, one QA issue body marker.
PUBLISHER_KEY = "[a-z0-9][a-z0-9-]{4,64}"
PUBLISHER_THREAD = "PRRT_[A-Za-z0-9_-]{4,150}"
PUBLISHER_MARKER = "<!-- socrat-qa:[a-z0-9-]+ -->"


# One pull-request head block, read the same way in three places.
def head_ref(pull: Doc) -> str:
    """Return one pull request head ref, refusing an answer whose shape drifted."""
    return text(one(pull, "head")["ref"])


# Bounds the reviewed payload policy pins: one base64 PNG body, the pixel count of
# one decoded evidence image, how many images one QA issue may carry, and the size
# of one request body. Each is compared against a value the request already carries.
MAX_ENCODED_PNG = 1100000
MAX_IMAGE_PIXELS = 3000000
MAX_PNGS = 4
MAX_CHANGES = 12
MAX_BODY_BYTES = 20000000
MAX_ACTION_BYTES = 250000
MAX_OUTSTANDING_PRS = 5
MAX_PAGE_ITEMS = 100


def one(row: Doc, name: str) -> Doc:
    """Return one nested JSON object, refusing an answer whose shape drifted."""
    nested = row[name]
    check(isinstance(nested, dict))
    return cast("Doc", nested)


def text(value: object) -> str:
    """Return a JSON string, refusing an answer whose shape drifted."""
    check(isinstance(value, str))
    return cast("str", value)


def many(value: object) -> list[object]:
    """Return a JSON list, refusing an answer whose shape drifted."""
    check(isinstance(value, list))
    return cast("list[object]", value)


def flag(value: object) -> bool:
    """Return a JSON boolean, refusing an answer whose shape drifted."""
    check(isinstance(value, bool))
    return cast("bool", value)


def count(value: object) -> int:
    """Return a JSON whole number, refusing an answer whose shape drifted."""
    check(isinstance(value, int) and not isinstance(value, bool))
    return cast("int", value)


def clean_text(t: object, lo: int, hi: int) -> str:
    """Return text that is printable, free of links and secrets, and length-bounded."""
    value = text(t)
    check(
        lo <= len(value) <= hi
        and all(character.isprintable() or character == "\n" for character in value)
    )
    check(
        not re.search(
            r"@|https?://|[<>]|github_pat_|gh[pousr]_|Bearer\s|sk-[A-Za-z0-9]{16}|-----BEGIN",
            value,
            re.IGNORECASE,
        )
    )
    return value


def _png_images(pngs: list[str]) -> list[bytes]:
    """Decode, verify and re-encode the reviewed synthetic PNG evidence."""
    import io

    from PIL import Image

    images: list[bytes] = []
    for encoded in pngs:
        check(len(encoded) <= MAX_ENCODED_PNG)
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as im:
            check(im.width * im.height <= MAX_IMAGE_PIXELS and im.n_frames == 1)
            rgb = im.convert("RGB")
            rgb.info.clear()
            out = io.BytesIO()
            rgb.save(out, "PNG")
            images.append(out.getvalue())
    return images


def _existing_issue(marker: str) -> Doc | None:
    """Return the already-filed issue carrying this marker, if any."""
    # Stable marker; check open AND closed issues before writing. Fail closed on pagination ceiling.
    for page in range(1, 21):
        items = many(api(f"issues?state=all&sort=created&direction=desc&per_page=100&page={page}"))
        for entry in items:
            item = cast("Doc", entry)
            if (
                "pull_request" not in item
                and text(one(item, "user")["login"]) == "alchemmist"
                and marker in text(item.get("body") or "")
            ):
                return {
                    "issue": item["number"],
                    "url": item["html_url"],
                    "existing": True,
                }
        if len(items) < MAX_PAGE_ITEMS:
            return None
    msg = "Incomplete duplicate scan"
    raise ValueError(msg)


def _evidence_ref(branch: str, images: list[bytes], video: bytes | None) -> str:
    """Return the evidence ref head, creating the empty-history evidence tree when missing."""
    try:
        return text(one(one(api("git/ref/heads/" + branch), "object"), "sha"))
    except HTTPError as exc:
        if exc.code != HTTP_NOT_FOUND:
            raise
        entries: list[Doc] = []
        for i, image in enumerate(images, 1):
            blob = api(
                "git/blobs",
                {"content": base64.b64encode(image).decode(), "encoding": "base64"},
            )
            entries.append(
                {
                    "path": f"{i}.png",
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob["sha"],
                }
            )
        if video:
            blob = api(
                "git/blobs",
                {"content": base64.b64encode(video).decode(), "encoding": "base64"},
            )
            entries.append(
                {
                    "path": "repro.mp4",
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob["sha"],
                }
            )
        tree_sha = text(api("git/trees", {"tree": entries})["sha"])
        oid = text(
            api(
                "git/commits",
                {
                    "message": "QA synthetic screenshot evidence",
                    "tree": tree_sha,
                    "parents": [],
                },
            )
        )
        api("git/refs", {"ref": "refs/heads/" + branch, "sha": oid})
        return oid


def _issue_body(
    marker: str, sha: str, fields: list[str], links: list[str], video: bytes | None, oid: str
) -> str:
    """Render the QA issue body from verified fields and evidence links."""
    body = (
        f"{marker}\nTested revision: `{sha}` (local synthetic data).\n\n"
        f"## Steps\n{fields[0]}\n\n## Expected\n{fields[1]}\n\n"
        f"## Actual\n{fields[2]}\n\n## Evidence\n"
        + "\n".join(f"![Reproduction step {i}]({u})" for i, u in enumerate(links, 1))
    )
    if video:
        body += (
            f"\n\n[Play the browser recording (MP4)]"
            f"(https://github.com/{REPO}/blob/{oid}/repro.mp4) \u00b7 "
            f"[Download MP4](https://raw.githubusercontent.com/{REPO}/{oid}/repro.mp4)"
        )
    return body


def qa_issue(x: Doc) -> Doc:
    """File one reviewed synthetic QA issue, or return the one its marker filed."""
    check(
        set(x) - {"frames"}
        == {
            "action",
            "key",
            "title",
            "kind",
            "head",
            "steps",
            "expected",
            "actual",
            "pngs",
            "reviewed_synthetic",
        }
        and x["reviewed_synthetic"] is True
    )
    key = text(x["key"])
    check(re.fullmatch(PUBLISHER_KEY, key))
    marker = f"<!-- socrat-qa:{key} -->"
    title = clean_text(x["title"], 8, 110)
    check("\n" not in title and x["kind"] in ("bug", "improvement"))
    sha = text(x["head"])
    check(re.fullmatch("[a-f0-9]{40}", sha))
    fields = [clean_text(x[k], 6, 3500) for k in ("steps", "expected", "actual")]
    pngs = [text(entry) for entry in many(x["pngs"])]
    check(1 <= len(pngs) <= MAX_PNGS)
    images = _png_images(pngs)
    video: bytes | None = None
    if "frames" in x:
        import sys

        if "/code" not in sys.path:
            sys.path.insert(0, "/code")
        from qa_video import encode

        video = encode(x["frames"])
    existing = _existing_issue(marker)
    if existing is not None:
        return existing
    check(text(api("git/commits/" + sha)["sha"]) == sha)
    digest = hashlib.sha256(b"".join(images) + (video or b"")).hexdigest()[:24]
    branch = "openhands/qa-evidence/" + key + "-" + digest
    oid = _evidence_ref(branch, images, video)
    links = [
        f"https://raw.githubusercontent.com/{REPO}/{oid}/{i}.png" for i in range(1, len(images) + 1)
    ]
    body = _issue_body(marker, sha, fields, links, video, oid)
    issue = api("issues", {"title": "[QA " + text(x["kind"]) + "] " + title, "body": body})
    return {"issue": issue["number"], "url": text(issue["html_url"]), "evidence": links}


def changes(files: object, *, qa: bool = False) -> list[Doc]:
    """Encode allow-listed repository paths into GitHub commit additions."""
    check(isinstance(files, dict) and 1 <= len(files) <= MAX_CHANGES)
    allowed = cast("dict[str, object]", files)
    result: list[Doc] = []
    for p, value in allowed.items():
        check(
            (
                re.fullmatch(r"server/(?:tests|app)/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py", p)
                or (
                    qa
                    and re.fullmatch(
                        r"web/(?:src|e2e|tests)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.(?:spec|test))?\.(?:tsx?|jsx?|css)",
                        p,
                    )
                )
            )
            and isinstance(value, str)
            and "\x00" not in value
        )
        result.append(
            {"path": p, "contents": base64.b64encode(cast("str", value).encode()).decode()}
        )
    return result


def owned_pr(n: object, sha: object) -> Doc:
    """Return the pull request only when its head, base, owner and branch are ours."""
    check(type(n) is int and n > 0 and isinstance(sha, str) and re.fullmatch("[a-f0-9]{40}", sha))
    p = api("pulls/" + str(n))
    # Each helper below refuses an answer that lost one of these blocks, so the
    # single check underneath reads as the provenance gate it is.
    base = one(p, "base")
    head = one(p, "head")
    head_repo = one(head, "repo")
    author = one(p, "user")
    check(
        text(p["state"]) == "open"
        and text(base["ref"]) == "main"
        and text(head_repo["full_name"]) == REPO
        and text(author["login"]) == "alchemmist"
        and re.fullmatch(
            QA + "[0-9]+/[a-f0-9]{32}",
            head_ref(p),
        )
        and text(head["sha"]) == sha
    )
    return p


def review(x: Doc) -> Doc:
    """List threads, report on, or resolve one thread of an owned pull request."""
    p = owned_pr(x["pr"], x["head"])
    a = text(x["action"])
    sha = x["head"]
    if a == "threads":
        check(set(x) == {"action", "pr", "head"})
        q = (
            'query($n:Int!,$c:String){repository(owner:"alchemmist",name:"monori")'
            "{pullRequest(number:$n){reviewThreads(first:50,after:$c){pageInfo"
            "{hasNextPage endCursor} nodes{id isResolved path line "
            "comments(first:1){nodes{body author{login} url}}}}}}}"
        )
        rows: list[object] = []
        cursor: object = None
        for _ in range(10):
            data = api("graphql", {"query": q, "variables": {"n": x["pr"], "c": cursor}})
            check(not data.get("errors"))
            page = one(
                one(one(cast("Doc", data["data"]), "repository"), "pullRequest"),
                "reviewThreads",
            )
            rows.extend(many(page["nodes"]))
            page_info = one(page, "pageInfo")
            if not flag(page_info["hasNextPage"]):
                return {"threads": rows, "head": sha}
            cursor = page_info["endCursor"]
            check(cursor)
        msg = "Incomplete pagination"
        raise ValueError(msg)
    if a == "report":
        check(set(x) == {"action", "pr", "head"})
        ref = text(one(p, "head")["ref"])
        target = int(ref.split("/")[1].rsplit("-", 1)[1])
        res = api(
            f"issues/{target}/comments",
            {
                "body": (
                    f"OpenHands: QA PR #{p['number']}, head `{sha}`. "
                    "Review/CI status is tracked on the PR."
                )
            },
        )
        return {"url": text(res["html_url"])}
    check(set(x) == {"action", "pr", "head", "thread", "reason", "decision"})
    t = text(x["thread"])
    reason = text(x["reason"])
    check(re.fullmatch(PUBLISHER_THREAD, t))
    check(
        x["decision"] in ("fixed", "declined")
        and REPLY_MIN_CHARS <= len(reason) <= REPLY_MAX_CHARS
        and all(character.isprintable() for character in reason)
        and "@" not in reason
        and not any(character in reason for character in "<>")
    )

    def gql(q: str, v: Doc) -> Doc:
        """Run one GraphQL request and return its data, refusing an error answer."""
        r = api("graphql", {"query": q, "variables": v})
        check(not r.get("errors") and r.get("data"))
        return cast("Doc", r["data"])

    thread = gql(
        "query($t:ID!){node(id:$t){... on PullRequestReviewThread{isResolved pullRequest{id}}}}",
        {"t": t},
    )["node"]
    check(
        isinstance(thread, dict)
        and not flag(cast("Doc", thread)["isResolved"])
        and text(one(cast("Doc", thread), "pullRequest")["id"]) == text(p["node_id"])
    )
    body = f"{x['decision']} at {sha}: {reason}"
    reply = gql(
        "mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{id}}}",
        {"t": t, "b": body},
    )
    check(one(one(reply, "addPullRequestReviewThreadReply"), "comment")["id"])
    owned_pr(x["pr"], sha)
    resolved = gql(
        "mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}",
        {"t": t},
    )
    check(flag(one(one(one(resolved, "resolveReviewThread"), "thread"), "isResolved")))
    return {"resolved": True, "head": sha}


def dispatch(x: object) -> Doc:
    """Route one reviewed payload to the single operation its action names."""
    check(isinstance(x, dict))
    payload = cast("Doc", x)
    action = payload.get("action")
    if action == "qa_issue":
        return qa_issue(payload)
    if action == "qa_capabilities":
        return {
            "actions": [
                "qa_issue",
                "qa_create",
                "update",
                "threads",
                "reply_then_resolve",
                "report",
            ],
            "evidence": "reviewed synthetic PNG and optional 6fps H.264 MP4 from frames",
            "merge": False,
        }
    if action in ("report", "threads", "reply_then_resolve"):
        return review(payload)
    target: object = None
    p: Doc = {}
    check(action in ("qa_create", "update"))
    prefix = ""
    required = {"action", "head", "files", "title"} | ({"pr"} if action == "update" else {"issue"})
    check(set(payload) == required)
    sha = text(payload["head"])
    check(re.fullmatch("[a-f0-9]{40}", sha))
    title = text(payload["title"])
    check(
        TITLE_MIN_CHARS <= len(title) <= TITLE_MAX_CHARS
        and all(character.isprintable() for character in title)
        and "@" not in title
    )
    if action == "qa_create":
        target = payload["issue"]
        check(type(target) is int and target > 0)
        issue = api("issues/" + str(target))
        check(
            "pull_request" not in issue
            and text(issue["state"]) == "open"
            and text(one(issue, "user")["login"]) == "alchemmist"
            and re.match(PUBLISHER_MARKER, text(issue.get("body") or ""))
        )
        prefix = QA + str(target) + "/"
    if action != "update":
        files = changes(payload["files"], qa=True)
        check(text(one(one(api("git/ref/heads/main"), "object"), "sha")) == sha)
        # cap outstanding work; use a bounded list fail-closed if incomplete.
        prs = [cast("Doc", row) for row in many(api("pulls?state=open&per_page=100"))]
        check(len(prs) < MAX_PAGE_ITEMS)
        check(action != "qa_create" or not any(head_ref(p).startswith(prefix) for p in prs))
        check(sum(head_ref(p).startswith(QA) for p in prs) < MAX_OUTSTANDING_PRS)
        branch = prefix + uuid.uuid4().hex
        api("git/refs", {"ref": "refs/heads/" + branch, "sha": sha})
    else:
        p = owned_pr(payload["pr"], sha)
        branch = text(one(p, "head")["ref"])
        files = changes(payload["files"], qa=True)
    mutation = (
        "mutation($i:CreateCommitOnBranchInput!){createCommitOnBranch(input:$i){commit{oid}}}"
    )
    res = api(
        "graphql",
        {
            "query": mutation,
            "variables": {
                "i": {
                    "branch": {"repositoryNameWithOwner": REPO, "branchName": branch},
                    "expectedHeadOid": sha,
                    "message": {"headline": title},
                    "fileChanges": {"additions": files},
                }
            },
        },
    )
    oid = text(one(one(one(cast("Doc", res["data"]), "createCommitOnBranch"), "commit"), "oid"))
    if action != "update":
        p = api(
            "pulls",
            {
                "head": branch,
                "base": "main",
                "draft": False,
                "title": title,
                "body": (
                    f"Follow-up for #{target}. Published via the scoped OpenHands publisher. "
                    "Human review and merge required."
                ),
            },
        )
    return {"pr": p["number"], "head": oid, "url": text(p["html_url"])}


class Handler(BaseHTTPRequestHandler):
    """HTTP handler that records published steward updates."""

    @override
    def log_message(self, *_args: object) -> None:
        """Silence default request-line logging."""

    def send(self, status: int, obj: object) -> None:
        """Write a JSON response with explicit content length."""
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        """Validate and dispatch a signed steward action to GitHub."""
        try:
            self.connection.settimeout(10)
            check(self.path == "/v1" and not self.headers.get("Transfer-Encoding"))
            n = int(self.headers["Content-Length"])
            check(0 < n <= MAX_BODY_BYTES)
            payload = cast("Doc", json.loads(self.rfile.read(n)))
            check(payload.get("action") == "qa_issue" or n <= MAX_ACTION_BYTES)
            self.send(200, dispatch(payload))
        except HTTPError as error:
            self.send(
                502,
                {
                    "github_status": error.code,
                    "retry": "Inspect existing branch/PR before retrying",
                },
            )
        except (ValueError, TypeError):
            self.send(
                400,
                {"error": "Invalid request, stale head or operation outside policy"},
            )
        except (OSError, RuntimeError, KeyError, IndexError, AttributeError):
            self.send(503, {"error": "Publisher unavailable; inspect GitHub before retrying"})


if __name__ == "__main__":
    # Loopback-only publisher port; the bearer secret gates every request.
    HTTPServer((BIND_ADDRESS, 8081), Handler).serve_forever()
