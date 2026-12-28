"""Reconcile public Monori pull requests with immutable beta manifests via Kosm."""

import json
import re
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if TYPE_CHECKING:
    from http.client import HTTPMessage


class Repo(TypedDict):
    """Repository reference carried inside pull-request head/base payloads."""

    full_name: str


class Head(TypedDict):
    """Pull-request head payload: the head SHA and its repository may both be absent."""

    sha: str
    repo: dict[str, str] | None


class Base(TypedDict):
    """Pull-request base payload naming the target repository."""

    repo: Repo


class Pull(TypedDict):
    """One pull request as served by the GitHub list endpoint."""

    number: int
    draft: bool
    head: Head


class ClosedPull(TypedDict):
    """One pull request as served by the single-pull endpoint."""

    state: str
    merged_at: str | None
    base: Base


class ListedClosedPull(ClosedPull):
    """Closed pull summary used only to defer checks during retention."""

    number: int


class ServiceMetadata(TypedDict):
    """Identity for guarded deletion and optional reconciliation annotations."""

    name: str
    uid: str
    annotations: NotRequired[dict[str, str]]


class KubeItem(TypedDict):
    """One KosmService object as listed by the Kubernetes API."""

    metadata: ServiceMetadata
    spec: dict[str, object]


class KubeList(TypedDict):
    """Kubernetes list envelope of KosmService objects."""

    items: list[KubeItem]


NS = "monori-beta"
REPO = "alchemmist/monori"
HARBOR = "harbor.socrat.alchemmist.xyz"
ACCEPT_MANIFESTS = (
    "application/vnd.oci.image.index.v1+json, "
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)
GITHUB_PAGE_SIZE = 100
ANONYMOUS_CLEANUP_LIMIT = 1
PREVIEW_CAPACITY = 14
GITHUB_FORBIDDEN = 403
GITHUB_THROTTLED = 429
HTTP_NOT_FOUND = 404
OPEN_PR_NAME = re.compile(r"monori-pr-[1-9][0-9]*")
HEAD_SHA_HEX = re.compile("[0-9a-f]{40}")
DIGEST_HEX = re.compile("sha256:[0-9a-f]{64}")
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = (
    "https://kubernetes.default.svc/apis/platform.kosm.io/v1alpha1/"
    "namespaces/monori-beta/kosmservices"
)


def fetch(
    url: str,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    body: object | None = None,
    context: ssl.SSLContext | None = None,
) -> object:
    """Issue one HTTP request and return parsed JSON or the HEAD headers."""
    req = Request(
        url,
        method=method,
        headers={},
        data=json.dumps(body).encode() if body is not None else None,
    )
    for name, value in (headers or {}).items():
        req.add_unredirected_header(name, value)
    with urlopen(req, timeout=20, context=context) as response:
        return response.headers if method == "HEAD" else json.load(response)


GITHUB_TOKEN_FILE = Path("/github/token")


def github_pulls(suffix: str) -> object:
    """Use a repository-scoped read credential only on the GitHub pulls API."""
    try:
        token = GITHUB_TOKEN_FILE.read_text().strip()
    except FileNotFoundError:
        token = ""
    headers = {"Authorization": "Bearer " + token} if token else {}
    return fetch(f"https://api.github.com/repos/{REPO}/pulls{suffix}", headers)


def kube(path: str = "", method: str = "GET", body: object | None = None) -> object:
    """Call the Kosm service API through the pod's service account identity."""
    headers = {
        "Authorization": "Bearer " + (SA / "token").read_text(),
        "Content-Type": (
            "application/merge-patch+json" if method == "PATCH" else "application/json"
        ),
    }
    return fetch(
        API + path,
        headers,
        method,
        body,
        ssl.create_default_context(cafile=str(SA / "ca.crt")),
    )


def image(name: str, sha: str) -> str | None:
    """Resolve the immutable harbor digest for one pull-request image, if uploaded."""
    registry = cast(
        "dict[str, dict[str, dict[str, object]]]",
        json.loads(Path("/registry/.dockerconfigjson").read_text()),
    )
    auth = str(registry["auths"][HARBOR]["auth"])
    repo = NS + "/" + name
    token = str(
        cast(
            "dict[str, object]",
            fetch(
                f"https://{HARBOR}/service/token"
                f"?service=harbor-registry&scope=repository:{repo}:pull",
                {"Authorization": "Basic " + auth},
            ),
        )["token"]
    )
    headers = {"Authorization": "Bearer " + token, "Accept": ACCEPT_MANIFESTS}
    try:
        digest = cast(
            "HTTPMessage",
            fetch(f"https://{HARBOR}/v2/{repo}/manifests/{sha}", headers, "HEAD"),
        )["Docker-Content-Digest"]
    except HTTPError as exc:
        if exc.code == HTTP_NOT_FOUND:
            return None
        raise
    if not DIGEST_HEX.fullmatch(str(digest or "")):
        msg = "Missing immutable registry digest"
        raise ValueError(msg)
    return f"{HARBOR}/{repo}@{digest}"


def sync_preview(existing: dict[str, KubeItem], name: str, sha: str, ref: str) -> None:
    """Keep the image spec and recorded source revision in sync independently."""
    obj = {
        "apiVersion": "platform.kosm.io/v1alpha1",
        "kind": "KosmService",
        "metadata": {
            "name": name,
            "annotations": {"monori.alchemmist.xyz/head-sha": sha},
        },
        "spec": {
            "image": ref,
            "port": 8000,
            "postgres": "pg-internal",
            "retention": "delete",
        },
    }
    if name not in existing:
        kube("", "POST", obj)
    elif (
        existing[name]["spec"] != obj["spec"]
        or existing[name]["metadata"].get("annotations", {}).get("monori.alchemmist.xyz/head-sha")
        != sha
    ):
        kube("/" + name, "PATCH", obj)


def cleanup_due(record: ClosedPull, now: datetime) -> bool:
    """Keep merged previews and their databases for three full days after merge."""
    if record["state"] != "closed" or record["base"]["repo"]["full_name"] != REPO:
        return False
    merged_at = record["merged_at"]
    return merged_at is None or now >= datetime.fromisoformat(merged_at) + timedelta(days=3)


def reconcile() -> None:
    """Mirror every open pull request onto the beta Kosm services it published."""
    existing = {
        str(x["metadata"]["name"]): x
        for x in cast("KubeList", kube())["items"]
        if OPEN_PR_NAME.fullmatch(str(x["metadata"]["name"]))
    }
    allocated = set(existing)
    opened: set[str] = set()
    page = 1
    while True:
        prs = cast(
            "list[Pull]",
            github_pulls(f"?state=open&per_page={GITHUB_PAGE_SIZE}&page={page}"),
        )
        for pr in prs:
            name = "monori-pr-" + str(int(str(pr["number"])))
            opened.add(name)
            if pr["draft"] or (pr["head"]["repo"] or {}).get("full_name") != REPO:
                continue
            sha = str(pr["head"]["sha"])
            if not HEAD_SHA_HEX.fullmatch(sha):
                msg = "Invalid head SHA"
                raise ValueError(msg)
            if name not in allocated and len(allocated) >= PREVIEW_CAPACITY:
                print(f"Preview capacity reached; deferring {name} until a later sweep", flush=True)
                continue
            ref = image(name, sha)
            if not ref:
                continue
            sync_preview(existing, name, sha, ref)
            allocated.add(name)
        if len(prs) < GITHUB_PAGE_SIZE:
            break
        page += 1
    try:
        cleanup_previews(existing, opened)
    except HTTPError as error:
        if not cleanup_rate_limited(error):
            raise
        print(
            "GitHub rate limit exhausted during cleanup; retained previews for next sweep",
            flush=True,
        )


def cleanup_rate_limited(error: HTTPError) -> bool:
    """Never mask a failed open-PR query, Kubernetes deletion or permission error."""
    if not error.url.startswith(f"https://api.github.com/repos/{REPO}/pulls"):
        return False
    return error.code == GITHUB_THROTTLED or (
        error.code == GITHUB_FORBIDDEN and error.headers.get("X-RateLimit-Remaining") == "0"
    )


def cleanup_previews(existing: dict[str, KubeItem], opened: set[str]) -> None:
    """Remove previews only after confirming the pull request cleanup window.

    Rotate anonymous checks past retained PRs older than the summary page.
    """
    candidates = existing.keys() - opened
    if len(candidates) > 1:
        recent = cast(
            "list[ListedClosedPull]",
            github_pulls(f"?state=closed&sort=updated&direction=desc&per_page={GITHUB_PAGE_SIZE}"),
        )
        now = datetime.now(UTC)
        for summary in recent:
            if not cleanup_due(summary, now):
                candidates.discard(f"monori-pr-{summary['number']}")
    ordered = sorted(candidates, key=lambda name: int(name.removeprefix("monori-pr-")))
    if ordered and not GITHUB_TOKEN_FILE.is_file():
        tick = int(datetime.now(UTC).timestamp()) // 600
        start = tick % len(ordered)
        ordered = ordered[start : start + ANONYMOUS_CLEANUP_LIMIT]
    for name in ordered:
        record = cast(
            "ClosedPull",
            github_pulls(f"/{name.split('-')[-1]}"),
        )
        if cleanup_due(record, datetime.now(UTC)):
            kube(
                "/" + name,
                "DELETE",
                {"preconditions": {"uid": existing[name]["metadata"]["uid"]}},
            )


if __name__ == "__main__":
    reconcile()
