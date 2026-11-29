"""Coverage-gated retention for the warm bucket only. Never remove objects directly."""

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Protocol
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from hour_copy import HOUR, ULID, Bucket, objstore_config, run

DAY = 86400000
FIVE = 300000
INVENTORY_ATTEMPTS = 13
# Retention ages in days: raw 5-day, 5m suppression at 90 days, two days of expiry slack.
RAW_RETENTION_DAYS = 5
FIVE_RETENTION_DAYS = 90
EXPIRY_SLACK_DAYS = 2
MARK_NAMES = ("deletion", "no-compact", "no-downsample")
MARK_FIELDS = {
    "deletion": "deletion_time",
    "no-compact": "no_compact_time",
    "no-downsample": "no_downsample_time",
}


class WarmBucket(Protocol):
    """The signed warm-bucket calls the cascade makes."""

    def listing(self, prefix: str = "", *, groups: bool = False) -> dict[str, int]:
        """List common prefixes with zero sizes in group mode."""
        ...

    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> bytes | None:
        """Return bounded object bytes, or None for a missing key when absent=True."""
        ...


def meta(value: bytes | str) -> dict[str, object]:
    """Decode one Thanos meta.json body into the fields this cascade reads."""
    decoded: object = json.loads(value)
    if not isinstance(decoded, dict):
        message = "expected a meta.json object"
        raise TypeError(message)
    return {str(k): v for k, v in decoded.items()}


def row_map(value: object) -> dict[str, object]:
    """Narrow a decoded JSON member to a row mapping."""
    if not isinstance(value, dict):
        message = "expected an object"
        raise TypeError(message)
    result: dict[str, object] = {}
    for key, item in value.items():
        result[str(key)] = item
    return result


def row_list(row: dict[str, object], field: str) -> list[str]:
    """Read one mandatory string-list field of a block row."""
    value = row[field]
    if not isinstance(value, list):
        message = field + " must be a list"
        raise TypeError(message)
    return [str(item) for item in value]


def row_str(row: dict[str, object], field: str) -> str:
    """Read one mandatory string field of a block row."""
    value = row[field]
    if not isinstance(value, str):
        message = field + " must be a string"
        raise TypeError(message)
    return value


def row_int(row: dict[str, object], field: str) -> int:
    """Read one mandatory numeric field of a block row."""
    value = row[field]
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        message = field + " must be a number"
        raise TypeError(message)
    return int(value)


def resolution(m: dict[str, object]) -> int:
    """Read the downsampling interval in milliseconds from Thanos block metadata."""
    thanos = row_map(m["thanos"])
    return row_int(row_map(thanos["downsample"]), "resolution")


def encloses(target: dict[str, object], source: dict[str, object], res: int) -> bool:
    """Require one complete successor; do not infer coverage from adjacent blocks."""
    ids = set(row_list(row_map(source["compaction"]), "sources"))
    return (
        resolution(target) == res
        and row_map(target["thanos"])["labels"] == row_map(source["thanos"])["labels"]
        and row_int(target, "minTime") <= row_int(source, "minTime")
        and row_int(source, "minTime") < row_int(source, "maxTime") <= row_int(target, "maxTime")
        and bool(ids)
        and ids <= set(row_list(row_map(target["compaction"]), "sources"))
        and row_int(row_map(target["stats"]), "numSamples") > 0
    )


def same_block(a: dict[str, object], b: dict[str, object]) -> bool:
    """Require equal ULIDs and ranges as well as mutual coverage at the same resolution."""
    return (
        a["ulid"] == b["ulid"]
        and a["minTime"] == b["minTime"]
        and a["maxTime"] == b["maxTime"]
        and encloses(a, b, resolution(b))
        and encloses(b, a, resolution(a))
    )


def get(url: str) -> object:
    """Return Thanos response data only for a successful reply without warnings."""
    with urlopen(url, timeout=30) as r:
        reply = row_map(json.load(r))
    if reply["status"] != "success" or reply.get("warnings"):
        msg = "incomplete Thanos response"
        raise OSError(msg)
    return reply["data"]


def get_row(url: str) -> dict[str, object]:
    """Read one Thanos API reply whose data section is a mapping."""
    return row_map(get(url))


def loaded(store: str) -> dict[str, dict[str, object]]:
    """Index loaded blocks by ULID, rejecting an inventory that reports a Store error."""
    d: dict[str, object] = {}
    for attempt in range(INVENTORY_ATTEMPTS):
        try:
            d = get_row("http://" + store + ":10902/api/v1/blocks?view=loaded")
            break
        except URLError as exc:
            refused = isinstance(exc.reason, ConnectionRefusedError)
            if not refused or attempt == INVENTORY_ATTEMPTS - 1:
                raise
            print(f"{store}: connection refused; retrying inventory in 10s", flush=True)
            time.sleep(10)
    if d.get("err"):
        msg = "Store cannot load its inventory"
        raise OSError(msg)
    blocks = d["blocks"]
    if not isinstance(blocks, list):
        msg = "Store inventory is not a list"
        raise TypeError(msg)
    return {row_str(row, "ulid"): row for row in map(row_map, blocks)}


def serves(store: str, block: dict[str, object], source: dict[str, object]) -> bool:
    """Probe for samples through the named Store at the source midpoint and successor resolution."""
    # A positive Store-only read supplements the exact loaded-block, range and lineage checks.
    t = (row_int(source, "minTime") + row_int(source, "maxTime")) // 2000
    q = urlencode(
        {
            "query": 'count(count_over_time(up{job="node-exporter"}[2h]))',
            "time": t,
            "max_source_resolution": str(resolution(block) // 1000) + "s",
            "partial_response": "false",
            "storeMatch[]": '{__address__="'
            + store
            + '.cattle-monitoring-system.svc.cluster.local:10901"}',
        }
    )
    result = get_row("http://thanos-query:9090/api/v1/query?" + q)["result"]
    if not isinstance(result, list):
        msg = "query result is not a list"
        raise TypeError(msg)
    return any(float(row_list(row_map(row), "value")[1]) > 0 for row in result)


def marker(b: WarmBucket, uid: str, name: str, *, apply: bool) -> bool:
    """Keep existing marks; in apply mode write missing marks and verify them by reading back."""
    key = uid + "/" + name + "-mark.json"
    if not ULID.fullmatch(uid) or name not in MARK_NAMES:
        msg = "invalid mark"
        raise ValueError(msg)
    if b.read(key, method="HEAD", absent=True) is not None:
        return True
    print("mark" if apply else "would mark", name, uid, flush=True)
    if not apply:
        return False
    field = MARK_FIELDS[name]
    body = {
        "version": 1,
        "id": uid,
        field: int(time.time()),
        "details": "verified tier cascade",
    }
    if name != "deletion":
        body["reason"] = "manual"
    b.read(key, method="PUT", payload=json.dumps(body).encode())
    readback = b.read(key)
    if readback is None:
        msg = "marker readback missing"
        raise OSError(msg)
    if json.loads(readback) != body:
        msg = "marker readback mismatch"
        raise OSError(msg)
    return True


def current(b: WarmBucket, m: dict[str, object]) -> bool:
    """Recheck that the object still carries this exact unmarked metadata."""
    p = row_str(m, "ulid") + "/"
    marked = b.read(p + "deletion-mark.json", method="HEAD", absent=True) is not None
    latest = b.read(p + "meta.json")
    return not marked and latest is not None and json.loads(latest) == m


def cold_ok(dest: Path, m: dict[str, object]) -> bool:
    """Require the identical block, unmarked and with index and chunks, on the cold shelf."""
    p = dest / row_str(m, "ulid")
    return (
        not (p / "deletion-mark.json").exists()
        and (p / "index").is_file()
        and (p / "meta.json").is_file()
        and same_block(meta((p / "meta.json").read_bytes()), m)
        and any((p / "chunks").glob("[0-9]*"))
    )


def raw_covered(
    b: WarmBucket,
    active: dict[str, dict[str, object]],
    warm: dict[str, dict[str, object]],
    m: dict[str, object],
) -> bool:
    """Find a loaded 5m successor that covers the raw block and answers a Store read."""
    for k, t in active.items():
        if (
            encloses(t, m, FIVE)
            and k in warm
            and same_block(warm[k], t)
            and current(b, t)
            and serves("thanos-store", t, m)
            and current(b, m)
        ):
            return True
    return False


def hour_attested(b: WarmBucket, dest: Path, confirmed: set[str], uid: str) -> bool:
    """Require the hour-copy run, or its on-disk receipt, to attest the block."""
    if uid in confirmed:
        return True
    receipt = dest / ".tier-receipts" / uid
    if not receipt.is_file():
        return False
    local = b.read(uid + "/meta.json")
    if local is None:
        msg = "missing local metadata for receipt check"
        raise OSError(msg)
    digest = hashlib.sha256(local).hexdigest()
    return row_map(json.loads(receipt.read_bytes()))["meta_sha256"] == digest


def release_hour(
    b: WarmBucket,
    dest: Path,
    active: dict[str, dict[str, object]],
    m: dict[str, object],
    t: dict[str, object],
    *,
    apply: bool,
) -> None:
    """Mark every still-live overlapping 5m parent, then release the covered hour."""
    parents = [
        v
        for v in active.values()
        if resolution(v) == FIVE
        and row_map(v["thanos"])["labels"] == row_map(m["thanos"])["labels"]
        and row_int(v, "minTime") < row_int(m, "maxTime")
        and row_int(m, "minTime") < row_int(v, "maxTime")
    ]
    if not all(encloses(t, v, HOUR) for v in parents):
        return
    for v in parents:
        if current(b, v):
            marker(b, row_str(v, "ulid"), "no-compact", apply=apply)
            marker(b, row_str(v, "ulid"), "no-downsample", apply=apply)
    if cold_ok(dest, t):
        marker(b, row_str(m, "ulid"), "deletion", apply=apply)


def five_marks(
    b: WarmBucket,
    uid: str,
    m: dict[str, object],
    age: int,
    now: int,
    t: dict[str, object],
    *,
    apply: bool,
) -> None:
    """Retire an aged 5m block, or suppress its regeneration, once the hour covers it."""
    if now - row_int(t, "maxTime") >= (730 - EXPIRY_SLACK_DAYS) * DAY:
        # Never retire a 5m parent on the basis of an hourly file near its own expiry.
        return
    if not current(b, m):
        return
    if age >= FIVE_RETENTION_DAYS * DAY:
        marker(b, uid, "deletion", apply=apply)
        return
    # Do not let compaction generate a fresh 5m ULID without the suppression marker.
    marker(b, uid, "no-compact", apply=apply)
    marker(b, uid, "no-downsample", apply=apply)


def active_blocks(b: WarmBucket) -> dict[str, dict[str, object]]:
    """Index every unmarked warm object whose metadata agrees with its prefix."""
    active: dict[str, dict[str, object]] = {}
    for prefix in b.listing(groups=True):
        uid = prefix.rstrip("/")
        if (
            not ULID.fullmatch(uid)
            or b.read(prefix + "deletion-mark.json", method="HEAD", absent=True) is not None
        ):
            continue
        raw = b.read(prefix + "meta.json", absent=True)
        if raw is None:
            continue
        m = meta(raw)
        if m["ulid"] != uid:
            msg = "unexpected block id"
            raise ValueError(msg)
        active[uid] = m
    return active


def tiers(b: WarmBucket, dest: Path, confirmed: set[str], *, apply: bool = False) -> None:
    """Evaluate warm blocks for retention marks using successor coverage and Store readbacks."""
    warm, cold = loaded("thanos-store"), loaded("thanos-store-1h")
    active = active_blocks(b)
    print(
        "tier inventory warm raw/5m/1h",
        [sum(resolution(m) == r for m in active.values()) for r in (0, FIVE, HOUR)],
        "loaded cold",
        len(cold),
        "apply",
        apply,
        flush=True,
    )
    now = int(time.time() * 1000)

    for uid, m in active.items():
        res = resolution(m)
        age = now - row_int(m, "maxTime")
        if res == 0 and age >= RAW_RETENTION_DAYS * DAY and raw_covered(b, active, warm, m):
            marker(b, uid, "deletion", apply=apply)
        if res not in (FIVE, HOUR):
            continue
        for t in cold.values():
            if not encloses(t, m, HOUR) or not cold_ok(dest, t):
                continue
            if not serves("thanos-store-1h", t, m):
                continue
            if res == FIVE:
                five_marks(b, uid, m, age, now, t, apply=apply)
            if res == HOUR and hour_attested(b, dest, confirmed, uid) and current(b, m):
                # Suppress regeneration from every still-live overlapping parent before release.
                release_hour(b, dest, active, m, t, apply=apply)
            break


if __name__ == "__main__":
    raw: object = json.loads(Path("/s3/objstore.yml").read_bytes())["config"]
    b = Bucket(objstore_config(raw))
    dest = Path(os.environ["HOUR_DIRECTORY"])
    tiers(b, dest, run(b, dest), apply=os.environ.get("APPLY_TIER_MARKS") == "true")
