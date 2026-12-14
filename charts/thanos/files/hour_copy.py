"""Publish verified hourly S3 blocks; tier.py separately handles retention markers."""

import contextlib
import ctypes
import datetime
import hashlib
import hmac
import http.client
import io
import json
import os
import re
import shutil
import ssl
import tempfile
import time
from pathlib import Path
from typing import TypedDict, overload
from urllib.parse import quote, urlencode
from xml.etree import ElementTree as ET

ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
HOUR = 3600000
METADATA_LIMIT = 16 * 1024**2
CHUNK = 1024**2
HEADROOM = 10 * 2**30
RETENTION_SECONDS = 730 * 86400
AT_FDCWD = -100
RENAME_NOREPLACE = 1
NOT_FOUND = 404
OK = 200
type Digest = tuple[int, str]
type Block = dict[str, object]


class ThanosMeta(TypedDict):
    """The Thanos fields of a block metadata file that govern warm-copy eligibility."""

    labels: dict[str, str]
    downsample: dict[str, object]


class ObjectStoreConfig(TypedDict):
    """Path-style S3 connection settings from the objstore secret's config mapping."""

    endpoint: str
    bucket: str
    access_key: str
    secret_key: str
    http_config: object


class Meta(TypedDict):
    """The verified subset of meta.json this publisher reads."""

    ulid: str
    minTime: int
    maxTime: int
    compaction: dict[str, list[str]]
    thanos: ThanosMeta


class Bucket:
    """Issue signed path-style S3 requests to the configured workshop bucket."""

    def __init__(self, cfg: ObjectStoreConfig) -> None:
        """Use the object-store configuration's CA file to verify the S3 endpoint."""
        self.cfg = cfg
        tls = cfg["http_config"]
        if not isinstance(tls, dict):
            message = "http_config must be a mapping"
            raise TypeError(message)
        self.ctx = ssl.create_default_context(cafile=ca_file(tls))

    @overload
    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        sink: None = None,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> bytes | None: ...

    @overload
    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        sink: io.BufferedIOBase,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> Digest | None: ...

    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        sink: io.BufferedIOBase | None = None,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> bytes | Digest | None:
        """Return bounded bytes or stream to a sink for a (size, SHA-256) pair.

        With absent=True, a 404 returns None rather than raising.
        """
        c = self.cfg
        now = datetime.datetime.now(datetime.UTC)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        day = stamp[:8]
        host = c["endpoint"]
        path = "/" + c["bucket"] + "/" + quote(key, safe="/")
        q = urlencode(sorted((query or {}).items()), quote_via=quote)
        digest = hashlib.sha256(payload or b"").hexdigest()
        hdrs = {"host": host, "x-amz-content-sha256": digest, "x-amz-date": stamp}
        names = ";".join(hdrs)
        canon = "\n".join(
            [
                method,
                path,
                q,
                "".join(f"{k}:{v}\n" for k, v in hdrs.items()),
                names,
                digest,
            ]
        )
        scope = day + "/us-east-1/s3/aws4_request"
        sig = ("AWS4" + c["secret_key"]).encode()
        for part in (day, "us-east-1", "s3", "aws4_request"):
            sig = hmac.digest(sig, part.encode(), "sha256")
        message = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                stamp,
                scope,
                hashlib.sha256(canon.encode()).hexdigest(),
            ]
        )
        signature = hmac.digest(sig, message.encode(), "sha256").hex()
        credential = c["access_key"]
        hdrs["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={credential}/{scope}, "
            f"SignedHeaders={names}, Signature={signature}"
        )
        conn = http.client.HTTPSConnection(host, context=self.ctx, timeout=120)
        try:
            conn.request(method, path + ("?" + q if q else ""), body=payload, headers=hdrs)
            res = conn.getresponse()
            if absent and res.status == NOT_FOUND:
                return None
            if res.status != OK:
                msg = f"{method} {key}: status {res.status}"
                raise OSError(msg)
            if sink is None:
                body = res.read(METADATA_LIMIT + 1)
                if len(body) > METADATA_LIMIT:
                    msg = "unexpected metadata size"
                    raise ValueError(msg)
                return body
            h = hashlib.sha256()
            n = 0
            while chunk := res.read(CHUNK):
                sink.write(chunk)
                h.update(chunk)
                n += len(chunk)
            return n, h.hexdigest()
        finally:
            conn.close()

    def _listing_page(self, query: dict[str, str]) -> bytes | None:
        """Retry only refused initial bucket listings during pod network startup."""
        if not query["prefix"] and "continuation-token" not in query:
            for delay in (1, 2, 4, 8, 15, 30, 30):
                try:
                    return self.read(query=query)
                except ConnectionRefusedError:
                    print(f"Initial inventory connection refused; retrying in {delay}s", flush=True)
                    time.sleep(delay)
        return self.read(query=query)

    def listing(self, prefix: str = "", *, groups: bool = False) -> dict[str, int]:
        """List all keys with sizes, or all common prefixes with zero sizes in group mode."""
        q = {"list-type": "2", "prefix": prefix}
        result = {}
        if groups:
            q["delimiter"] = "/"
        while True:
            body = self._listing_page(q)
            if not isinstance(body, bytes):
                message = "listing must return bytes"
                raise TypeError(message)
            root = parse_listing(body)
            for item in root.findall("{*}CommonPrefixes" if groups else "{*}Contents"):
                k = item.findtext("{*}Prefix" if groups else "{*}Key")
                if k is None:
                    message = "listing entry without a key"
                    raise ValueError(message)
                result[k] = 0 if groups else int(item.findtext("{*}Size") or "")
            if root.findtext("{*}IsTruncated") == "false":
                return result
            tok = root.findtext("{*}NextContinuationToken")
            if not tok or tok == q.get("continuation-token"):
                msg = "bad continuation"
                raise ValueError(msg)
            q["continuation-token"] = tok


def parse_listing(body: bytes) -> ET.Element:
    """Parse the signed endpoint's listing document with entity features disabled."""

    class ListingBuilder(ET.TreeBuilder):
        def doctype(self, _name: str, _pubid: str | None, _system: str | None) -> None:
            msg = "listing document types are forbidden"
            raise ValueError(msg)

    parser = ET.XMLParser(target=ListingBuilder())
    parser.feed(body)
    return parser.close()


def ca_file(tls: dict[str, object]) -> str:
    """Return the CA bundle path from an object-store TLS configuration mapping."""
    inner = tls.get("tls_config")
    if not isinstance(inner, dict):
        message = "tls_config must be a mapping"
        raise TypeError(message)
    return str(inner["ca_file"])


def objstore_config(raw: object) -> ObjectStoreConfig:
    """Check the objstore secret's config mapping before opening a signed bucket."""
    row = row_map(raw)
    return {
        "endpoint": str(row["endpoint"]),
        "bucket": str(row["bucket"]),
        "access_key": str(row["access_key"]),
        "secret_key": str(row["secret_key"]),
        "http_config": row["http_config"],
    }


def json_row(body: bytes) -> Block:
    """Decode one JSON object into a checked row mapping."""
    with contextlib.suppress(UnicodeDecodeError):
        body.decode()
    decoded: object = json.loads(body)
    return row_map(decoded)


def row_map(value: object) -> dict[str, object]:
    """Narrow a decoded JSON member to a row mapping."""
    if not isinstance(value, dict):
        message = "expected an object"
        raise TypeError(message)
    result: dict[str, object] = {}
    for key, item in value.items():
        result[str(key)] = item
    return result


def row_int(row: dict[str, object], field: str) -> int:
    """Read one mandatory numeric field of a block row."""
    value = row[field]
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        message = field + " must be a number"
        raise TypeError(message)
    return int(value)


def row_list(row: dict[str, object], field: str) -> list[str]:
    """Read one mandatory string-list field of a block row."""
    value = row[field]
    if not isinstance(value, list):
        message = field + " must be a list"
        raise TypeError(message)
    return [str(item) for item in value]


def covers(target: Block, source: Block) -> bool:
    """Require matching labels and downsample metadata, and full interval and source coverage."""
    a = row_map(target["thanos"])
    b = row_map(source["thanos"])
    src = set(row_list(row_map(source["compaction"]), "sources"))
    return (
        bool(src)
        and a.get("labels") == b.get("labels")
        and a.get("downsample") == b.get("downsample")
        and row_int(target, "minTime") <= row_int(source, "minTime")
        and row_int(target, "maxTime") >= row_int(source, "maxTime")
        and src <= set(row_list(row_map(target["compaction"]), "sources"))
    )


def hashes(root: Path) -> dict[str, Digest]:
    """Index relative file names by size and SHA-256, refusing symlinks in the block tree."""
    out = {}
    for f in root.rglob("*"):
        if f.is_symlink():
            msg = "unexpected symlink"
            raise ValueError(msg)
        if f.is_file():
            with f.open("rb") as r:
                out[str(f.relative_to(root))] = (
                    f.stat().st_size,
                    hashlib.file_digest(r, "sha256").hexdigest(),
                )
    return out


def eligible(bucket: Bucket, prefix: str, dest: Path) -> tuple[str, bytes, Block] | None:
    """Return (uid, meta bytes, metadata) for one publishable hourly block, or None to skip.

    A block already compacted into a larger local block is never
    recreated, and unfinished uploads are skipped.
    """
    uid = prefix.rstrip("/")
    if not ULID.fullmatch(uid):
        return None
    meta = bucket.read(prefix + "meta.json", absent=True)
    if meta is None:
        return None
    m = json_row(meta)
    if m["ulid"] != uid:
        msg = "ULID mismatch"
        raise ValueError(msg)
    thanos = m.get("thanos")
    section = None if thanos is None else row_map(thanos).get("downsample")
    stale = row_int(m, "maxTime") < (time.time() - RETENTION_SECONDS) * 1000
    if stale or section is None or row_map(section).get("resolution") != HOUR:
        return None
    marked = bucket.read(prefix + "deletion-mark.json", method="HEAD", absent=True)
    if marked is not None or (dest / uid / "deletion-mark.json").exists():
        return None
    if (dest / uid).exists():
        return uid, meta, m
    compacted = any(
        covers(json_row(f.read_bytes()), m)
        for f in dest.glob("*/meta.json")
        if ULID.fullmatch(f.parent.name) and not (f.parent / "deletion-mark.json").exists()
    )
    return None if compacted else (uid, meta, m)


def inventory(bucket: Bucket, prefix: str, dest: Path) -> dict[str, int]:
    """Require a complete unmarked chunk block on the shelf with enough headroom."""
    keys = bucket.listing(prefix)
    rel = {k[len(prefix) :]: n for k, n in keys.items()}
    if "deletion-mark.json" in rel:
        return rel
    if (
        not {"meta.json", "index"} <= rel.keys()
        or not any(k.startswith("chunks/") for k in rel)
        or any(not re.fullmatch(r"index|meta\.json|chunks/[0-9]+", k) for k in rel)
    ):
        message = "unexpected block inventory: " + prefix.rstrip("/")
        raise ValueError(message)
    if shutil.disk_usage(dest).free < sum(rel.values()) + HEADROOM:
        message = "hour shelf headroom too low"
        raise OSError(message)
    return rel


def _fsync_dir(path: Path) -> None:
    """Flush a directory's entries so a rename or link survives a crash."""
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_block(bucket: Bucket, prefix: str, stage: Path, rel: dict[str, int]) -> dict[str, Digest]:
    """Download every listed object into staging and return its (size, SHA-256) map."""
    expected: dict[str, Digest] = {}
    for k in sorted(rel, key=lambda k: (k == "meta.json", k)):
        f = stage / k
        f.parent.mkdir(exist_ok=True)
        with f.open("xb") as w:
            result = bucket.read(prefix + k, sink=w)
            w.flush()
            os.fsync(w.fileno())
        if not isinstance(result, tuple):
            message = "sink read returned no digest"
            raise OSError(message)
        expected[k] = result
        if result[0] != rel[k]:
            message = "object size mismatch"
            raise OSError(message)
    return expected


def publish(stage: Path, target: Path, dest: Path, expected: dict[str, Digest]) -> None:
    """Compare hashes, fsync staging, then renameat2 with RENAME_NOREPLACE.

    Staging directory entries are persisted before the block is made
    visible, and publication is a Linux renameat2(RENAME_NOREPLACE):
    atomic, never overwriting an existing block.
    """
    if hashes(stage) != expected:
        message = "block changed during copy"
        raise OSError(message)
    for sub in (stage / "chunks", stage):
        _fsync_dir(sub)
    if target.exists():
        if hashes(target) != expected:
            message = "existing block differs; refusing replacement"
            raise OSError(message)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    args = (AT_FDCWD, os.fsencode(stage), AT_FDCWD, os.fsencode(target), RENAME_NOREPLACE)
    if libc.renameat2(*args) != 0:
        raise OSError(ctypes.get_errno(), "publication refused")
    _fsync_dir(dest)


def record_receipt(dest: Path, uid: str, meta: bytes, expected: dict[str, Digest]) -> None:
    """Hard-link an immutable receipt, refusing one that contradicts an earlier copy.

    Proof is retained even when the local compactor later replaces
    this exact block.
    """
    receipts = dest / ".tier-receipts"
    receipts.mkdir(exist_ok=True)
    receipt = receipts / uid
    payload = {"meta_sha256": hashlib.sha256(meta).hexdigest(), "files": expected}
    body = json.dumps(payload, sort_keys=True).encode()
    if receipt.exists():
        if receipt.read_bytes() != body:
            message = "conflicting copy receipt"
            raise OSError(message)
        return
    with tempfile.NamedTemporaryFile(dir=receipts) as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
        os.link(f.name, receipt)
    _fsync_dir(receipts)


def copy_hour(bucket: Bucket, prefix: str, dest: Path) -> int:
    """Stage, verify, publish and receipt one hourly block; return its file count."""
    picked = eligible(bucket, prefix, dest)
    if picked is None:
        return 0
    uid, meta, _m = picked
    rel = inventory(bucket, prefix, dest)
    if "deletion-mark.json" in rel:
        return 0
    with tempfile.TemporaryDirectory(prefix=".warm-copy-", dir=dest) as temp:
        stage = Path(temp) / uid
        stage.mkdir()
        expected = stage_block(bucket, prefix, stage, rel)
        if (stage / "meta.json").read_bytes() != meta:
            message = "block changed during copy"
            raise OSError(message)
        final = bucket.listing(prefix)
        if prefix + "deletion-mark.json" in final:
            return 0
        if final != {prefix + k: n for k, n in rel.items()}:
            message = "block changed during copy"
            raise OSError(message)
        publish(stage, dest / uid, dest, expected)
        record_receipt(dest, uid, meta, expected)
    print("confirmed hour", uid, "files", len(rel), flush=True)
    return len(rel)


def run(bucket: Bucket, dest: Path) -> set[str]:
    """Verify and publish eligible hourly blocks without replacement; return confirmed ULIDs."""
    if not dest.is_dir():
        msg = "destination not mounted"
        raise ValueError(msg)
    confirmed = set()
    for prefix in sorted(bucket.listing(groups=True)):
        if copy_hour(bucket, prefix, dest):
            confirmed.add(prefix.rstrip("/"))
    print("hourly blocks confirmed", len(confirmed), flush=True)
    return confirmed


def main() -> None:
    """Publish the eligible hourly blocks into the mounted warm shelf."""
    raw: object = json.loads(Path("/s3/objstore.yml").read_text())["config"]
    run(Bucket(objstore_config(raw)), Path(os.environ["HOUR_DIRECTORY"]))


if __name__ == "__main__":
    main()
