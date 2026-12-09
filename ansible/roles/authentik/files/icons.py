"""Upload checksum-pinned icons and change only existing applications' meta_icon.

Authentik's list/detail endpoints return the property_mappings
M2M relation in different orders, so every member is preserved and
compared rather than incidental DB ordering. Media fetching carries
no API credential, signed URLs are never logged, and the persisted
meta_icon is the immutable static URL.
"""

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import socket
import urllib.parse
import urllib.request
import uuid
import xml.parsers.expat
from pathlib import Path
from typing import cast

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("root", type=Path)
parser.add_argument("--public-edge")
parser.add_argument("--only-slug")
parser.add_argument("--expected-inventory", type=Path)
args = parser.parse_args()
if args.public_edge:
    original = socket.getaddrinfo
    socket.getaddrinfo = lambda host, *a, **kw: original(
        args.public_edge if host == "auth.socrat.alchemmist.xyz" else host, *a, **kw
    )
root = args.root
assets = root / "service-icons"
lock_fd = os.open(root / "portal-icons.lock", os.O_WRONLY | os.O_CREAT, 0o600)
fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
uncertain = root / "portal-icons-uncertain.json"
if uncertain.exists():
    message = "Prior icon operation requires explicit receipt/state review"
    raise RuntimeError(message)
credentials = json.loads((root / "credentials.json").read_text())
headers = {"Authorization": "Bearer " + credentials["AUTHENTIK_BOOTSTRAP_TOKEN"]}
base = "https://auth.socrat.alchemmist.xyz/api/v3/"
SVG_DOCUMENT_END = True


def api(method: str, path: str, payload: object = None) -> object:
    """Call the Authentik API and decode its response when a body is present."""
    req = urllib.request.Request(
        base + path,
        method=method,
        headers={**headers, "Content-Type": "application/json"},
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    with urllib.request.urlopen(req, timeout=60) as response:
        body = response.read()
        return json.loads(body) if body else None


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded API reply to a mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one decoded API reply to a list."""
    return cast("list[object]", value)


def private_json(path: Path, value: object) -> None:
    """Write one exclusive owner-only JSON document."""
    with open(path, "x", opener=lambda p, f: os.open(p, f, 0o600)) as out:
        json.dump(value, out)


def normalize(value: object, key: str = "") -> object:
    """Render one application JSON document into copyable, order-neutral form."""
    if isinstance(value, dict):
        return {k: normalize(v, k) for k, v in value.items()}
    if isinstance(value, list):
        items = [normalize(v) for v in value]
        return (
            sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
            if key == "property_mappings"
            else items
        )
    return value


def stable(app: object) -> object:
    """Project away the icon URL fields so drift checks compare stable facts.

    The projected keys are the icon and its derived, possibly signed
    URL fields.
    """
    mapping = cast("dict[str, object]", app)
    return normalize(
        {
            k: v
            for k, v in mapping.items()
            if k not in {"meta_icon", "meta_icon_url", "meta_icon_themed_urls"}
        }
    )


def _svg_nodes(content: bytes) -> "list[tuple[str, dict[str, str]]]":
    """Parse one checksum-pinned SVG, refusing any entity declaration outright."""
    nodes: list[tuple[str, dict[str, str]]] = []

    def start(name: str, attributes: dict[str, str]) -> None:
        """Collect each opening element with its literal attributes."""
        nodes.append((name, dict(attributes)))

    def refuse_entity(*_args: object) -> None:
        """Refuse entity declarations inside the pinned icon source."""
        message = "SVG entity declarations are refused"
        raise ValueError(message)

    tree_parser = xml.parsers.expat.ParserCreate()
    tree_parser.StartElementHandler = start
    tree_parser.EntityDeclHandler = refuse_entity
    tree_parser.Parse(content, SVG_DOCUMENT_END)
    return nodes


inventory = _g(api("GET", "core/applications/?superuser_full_list=true&page_size=100"))
if _g(inventory["pagination"])["total_pages"] != 1:
    message = "Incomplete application inventory; no changes made"
    raise RuntimeError(message)
results = _l(inventory["results"])
applications = {cast("str", _g(a)["slug"]): _g(a) for a in results}
if len(applications) != len(results):
    message = "Duplicate application slug"
    raise RuntimeError(message)
if args.expected_inventory:
    fixture = _l(json.loads(args.expected_inventory.read_text()))
    expected = {cast("str", _g(a)["slug"]): _g(a) for a in fixture}
    if set(expected) != set(applications) or any(
        stable(expected[s]) != stable(a) or _g(expected[s])["meta_icon"] != _g(a)["meta_icon"]
        for s, a in applications.items()
    ):
        message = "Application inventory differs from reviewed audit; no changes made"
        raise RuntimeError(message)

plan = []
seen = set()
icon_sources = json.loads((assets / "sources.json").read_text())
files_entries = cast("dict[str, dict[str, object]]", _g(icon_sources)["files"])
for filename, source in files_entries.items():
    if Path(filename).name != filename or not filename.endswith(".svg"):
        message = "Invalid asset name"
        raise RuntimeError(message)
    content = (assets / filename).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != source["sha256"]:
        message = "Icon checksum mismatch: " + filename
        raise RuntimeError(message)
    for tag, attributes in _svg_nodes(content):
        name = tag.split("}")[-1].split(":")[-1]
        if name in {"script", "foreignObject"} or any(
            k.split("}")[-1].split(":")[-1].lower().startswith("on") for k in attributes
        ):
            message = "Unsafe SVG: " + filename
            raise RuntimeError(message)
        for key, value in attributes.items():
            if key.split("}")[-1].split(":")[-1] == "href" and not value.startswith(
                ("#", "data:image/png;base64,")
            ):
                message = "External SVG resource: " + filename
                raise RuntimeError(message)
    targets = source.get("applications", [Path(filename).stem])
    if not isinstance(targets, list):
        message = "Invalid icon application targets"
        raise TypeError(message)
    name = "https://auth.socrat.alchemmist.xyz/-/quiet-mono/v1/" + digest[:12] + "-" + filename
    for slug in targets:
        if not re.fullmatch(r"[a-z0-9-]+", slug) or slug in seen:
            message = "Invalid or duplicate application target"
            raise RuntimeError(message)
        seen.add(slug)
    if args.only_slug:
        targets = [slug for slug in targets if slug == args.only_slug]
    if targets:
        plan.append((filename, content, digest, name, targets))

run_id = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
private_json(root / ("portal-icons-before-" + run_id + ".json"), results)
private_json(uncertain, {"run": run_id, "targets": sorted(seen)})
changed = []
verified = []
for filename, _content, digest, name, targets in plan:
    url = name
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "auth.socrat.alchemmist.xyz":
        message = "Unexpected media origin; no credential forwarding"
        raise RuntimeError(message)
    with urllib.request.urlopen(url, timeout=60) as response:
        fetched = response.read()
    if hashlib.sha256(fetched).hexdigest() != digest:
        raise RuntimeError("Served media checksum mismatch: " + filename)
    for slug in targets:
        if slug not in applications:
            print("Skipped nonexistent application:", slug)
            continue
        before = _g(applications[slug])
        current = _g(api("GET", "core/applications/" + slug + "/"))
        if stable(current) != stable(before) or current["meta_icon"] != before["meta_icon"]:
            message = "Concurrent application change; review required: " + slug
            raise RuntimeError(message)
        if current["meta_icon"] != name:
            api("PATCH", "core/applications/" + slug + "/", {"meta_icon": name})
            changed.append(slug)
        after = _g(api("GET", "core/applications/" + slug + "/"))
        if stable(after) != stable(before) or after["meta_icon"] != name:
            message = "Icon-only postcondition failed: " + slug
            raise RuntimeError(message)
        if after.get("meta_icon_url", name) != name:
            message = "Resolved static icon URL mismatch: " + slug
            raise RuntimeError(message)
        verified.append(slug)
        print("Local portal icon verified:", slug)
private_json(
    root / ("portal-icons-receipt-" + run_id + ".json"),
    {"run": run_id, "changed": changed, "verified": verified},
)
uncertain.unlink()
print(
    "Completed:",
    len(changed),
    "changed;",
    len(verified),
    "verified; no other application fields changed",
)
