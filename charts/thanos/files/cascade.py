"""Plan and apply Thanos block cascades through the compactor."""

import io
import json
import os
import signal
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from http.client import HTTPResponse
from pathlib import Path
from types import FrameType
from typing import Never, TypedDict

Block = dict[str, object]
JsonMap = dict[str, object]
Runner = Callable[[list[str]], str]


def json_map(document: JsonMap, field: str) -> JsonMap:
    """Read one nested object from decoded JSON, treating null and absence as empty."""
    nested = document.get(field)
    if nested is None:
        return {}
    if not isinstance(nested, dict):
        message = f"{field} must be a JSON object"
        raise TypeError(message)
    return {str(key): value for key, value in nested.items()}


def json_int(document: JsonMap, field: str) -> int:
    """Read one mandatory integer from decoded JSON."""
    value = document[field]
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        message = f"{field} must be a number"
        raise TypeError(message)
    return int(value)


def block_millis(block: Block, field: str) -> int:
    """Read one mandatory millisecond field of a block row."""
    return json_int(block, field)


def block_ulid(block: Block) -> str:
    """Read the ULID of a block row."""
    return str(block["ulid"])


def block_resolution(block: Block) -> int:
    """Read the downsampling resolution of a block row in milliseconds."""
    return json_int(block, "resolution")


def block_marked(block: Block) -> bool:
    """Report whether a block row already carries a deletion mark."""
    return bool(block.get("deletionMark"))


class Plan(TypedDict):
    """ULID lists chosen by the cascade planner, in stable order."""

    copyFive: list[str]
    copyHour: list[str]
    markRaw: list[str]
    markFiveSource: list[str]
    markHourSource: list[str]
    markFiveShelf: list[str]


RAW_RESOLUTION = 0
FIVE_RESOLUTION = 300000
HOUR_RESOLUTION = 3600000
RAW_KEEP_MS = 5 * 86400000
FIVE_KEEP_MS = 30 * 86400000
DISK_FLOOR_BYTES = 40 * 1024**3
FIVE_BYTES_PER_DAY = int(0.35 * 1024**3)
DAY_MS = 86400000
FRESH_SAMPLE_SECONDS = 120


def fully_covered(block: Block, covers: Iterable[Block]) -> bool:
    """Check that unmarked intervals span the block without a gap."""
    start = block_millis(block, "minTime")
    end = block_millis(block, "maxTime")
    if end <= start:
        return True
    intervals = sorted(
        (block_millis(cover, "minTime"), block_millis(cover, "maxTime"))
        for cover in covers
        if not block_marked(cover)
        and block_millis(cover, "maxTime") > block_millis(cover, "minTime")
    )
    cursor = start
    for left, right in intervals:
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return cursor >= end


def block_bytes(block: Block) -> int:
    """Use the recorded size, or estimate 5m bytes from the block duration."""
    if block.get("bytes") is not None:
        return json_int(block, "bytes")
    span = max(0, block_millis(block, "maxTime") - block_millis(block, "minTime")) / DAY_MS
    return int(span * FIVE_BYTES_PER_DAY)


def selected(blocks: Iterable[Block]) -> list[str]:
    """Return ULIDs in stable order for the plan output."""
    return sorted(block_ulid(block) for block in blocks)


def _five_source_blocks(
    raw_fives: list[Block],
    raw_hours: list[Block],
    shelf_five_ids: set[str],
    *,
    five_reachable: bool,
) -> tuple[list[Block], list[Block]]:
    copy_five: list[Block] = []
    mark_five_source: list[Block] = []
    if five_reachable:
        for block in raw_fives:
            if block_marked(block) or not fully_covered(block, raw_hours):
                continue
            if block_ulid(block) in shelf_five_ids:
                mark_five_source.append(block)
            else:
                copy_five.append(block)
    return copy_five, mark_five_source


def _hour_source_blocks(
    raw_hours: list[Block],
    shelf_hour_ids: set[str],
    *,
    hour_reachable: bool,
) -> tuple[list[Block], list[Block]]:
    copy_hour: list[Block] = []
    mark_hour_source: list[Block] = []
    if hour_reachable:
        for block in raw_hours:
            if block_marked(block):
                continue
            if block_ulid(block) in shelf_hour_ids:
                mark_hour_source.append(block)
            else:
                copy_hour.append(block)
    return copy_hour, mark_hour_source


def _five_shelf_removals(
    five_blocks: list[Block],
    shelf_hours: list[Block],
    *,
    hour_reachable: bool,
    now_ms: int,
    disk_free_bytes: int | None,
) -> list[Block]:
    chosen: list[Block] = []
    if hour_reachable:
        eligible = [
            block
            for block in five_blocks
            if block_resolution(block) == FIVE_RESOLUTION
            and not block_marked(block)
            and fully_covered(block, shelf_hours)
        ]
        aged = [
            block for block in eligible if block_millis(block, "maxTime") <= now_ms - FIVE_KEEP_MS
        ]
        chosen = list(aged)
        if disk_free_bytes is not None and disk_free_bytes < DISK_FLOOR_BYTES:
            deficit = DISK_FLOOR_BYTES - disk_free_bytes
            freed = sum(block_bytes(block) for block in chosen)
            rest = sorted(
                (block for block in eligible if block not in chosen),
                key=lambda block: (block_millis(block, "minTime"), block_ulid(block)),
            )
            for block in rest:
                if freed >= deficit:
                    break
                chosen.append(block)
                freed += block_bytes(block)
    return chosen


def plan(
    raw_blocks: list[Block],
    five_blocks: list[Block],
    hour_blocks: list[Block],
    now_ms: int,
    disk_free_bytes: int | None,
    *,
    five_reachable: bool,
    hour_reachable: bool,
) -> Plan:
    """Choose copies and deletion marks from the supplied inventories without performing I/O."""
    raw_hours = [block for block in raw_blocks if block_resolution(block) == HOUR_RESOLUTION]
    raw_fives = [block for block in raw_blocks if block_resolution(block) == FIVE_RESOLUTION]
    shelf_five_ids = {block_ulid(block) for block in five_blocks}
    shelf_hour_ids = {block_ulid(block) for block in hour_blocks}
    shelf_hours = [block for block in hour_blocks if block_resolution(block) == HOUR_RESOLUTION]

    copy_five, mark_five_source = _five_source_blocks(
        raw_fives, raw_hours, shelf_five_ids, five_reachable=five_reachable
    )
    copy_hour, mark_hour_source = _hour_source_blocks(
        raw_hours, shelf_hour_ids, hour_reachable=hour_reachable
    )

    mark_raw = [
        block
        for block in raw_blocks
        if block_resolution(block) == RAW_RESOLUTION
        and not block_marked(block)
        and block_millis(block, "maxTime") <= now_ms - RAW_KEEP_MS
        and fully_covered(block, raw_fives)
    ]

    mark_five_shelf = _five_shelf_removals(
        five_blocks,
        shelf_hours,
        hour_reachable=hour_reachable,
        now_ms=now_ms,
        disk_free_bytes=disk_free_bytes,
    )

    return {
        "copyFive": selected(copy_five),
        "copyHour": selected(copy_hour),
        "markRaw": selected(mark_raw),
        "markFiveSource": selected(mark_five_source),
        "markHourSource": selected(mark_hour_source),
        "markFiveShelf": selected(mark_five_shelf),
    }


def parse_ls(text: str) -> list[Block]:
    """Decode consecutive Thanos metadata objects, including multiline JSON, into block rows."""
    decoder = json.JSONDecoder()
    blocks = []
    index = 0
    length = len(text)
    while index < length:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            break
        decoded, index = decoder.raw_decode(text, index)
        if not isinstance(decoded, dict):
            message = "block metadata must be a JSON object"
            raise TypeError(message)
        meta: JsonMap = {str(key): value for key, value in decoded.items()}
        downsample = json_map(json_map(meta, "thanos"), "downsample")
        blocks.append(
            {
                "ulid": str(meta["ulid"]),
                "minTime": json_int(meta, "minTime"),
                "maxTime": json_int(meta, "maxTime"),
                "resolution": block_resolution(downsample)
                if downsample.get("resolution") is not None
                else 0,
                "deletionMark": False,
            }
        )
    return blocks


def apply_deletion_marks(blocks: list[Block], unmarked_ulids: Iterable[str]) -> list[Block]:
    """Flag rows in place when their ULIDs are absent from the unmarked listing."""
    unmarked = set(unmarked_ulids)
    for block in blocks:
        block["deletionMark"] = block["ulid"] not in unmarked
    return blocks


def inventory_rows(payload: dict[str, object], field: str) -> list[Block]:
    """Read one optional block inventory from the CLI JSON payload."""
    rows = payload.get(field) or []
    if not isinstance(rows, list):
        message = f"{field} must be a list of block objects"
        raise TypeError(message)
    return [dict(row) for row in rows if isinstance(row, dict)]


def load_plan(payload: dict[str, object]) -> Plan:
    """Plan from CLI JSON; default missing inventories to empty and reachability flags to false."""
    free = payload.get("diskFreeBytes")
    return plan(
        inventory_rows(payload, "raw"),
        inventory_rows(payload, "five"),
        inventory_rows(payload, "hour"),
        json_int(payload, "nowMs"),
        None if free is None else json_int(payload, "diskFreeBytes"),
        five_reachable=bool(payload.get("fiveReachable")),
        hour_reachable=bool(payload.get("hourReachable")),
    )


def kubernetes_request(
    method: str,
    path: str,
    body: JsonMap | None = None,
    timeout: int = 30,
) -> JsonMap:
    """Send an in-cluster JSON request using the service account token and CA."""
    token = Path("/var/run/secrets/kubernetes.io/serviceaccount/token").read_text().strip()
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    context = ssl.create_default_context(
        cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
    )
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        f"https://{host}:{port}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/merge-patch+json",
        },
    )
    with urllib.request.urlopen(request, context=context, timeout=timeout) as response:
        raw = response.read()
    if not raw:
        return {}
    return json_map({"root": json.loads(raw)}, "root")


def nested_int(document: dict[str, object], section: str, field: str) -> int:
    """Read one optional integer from a nested Kubernetes object map."""
    inner = document.get(section)
    values = inner if isinstance(inner, dict) else {}
    value = values.get(field)
    return 0 if value is None else int(value)


def scale_compactor(namespace: str, name: str, replicas: int) -> None:
    """Patch the deployment scale; the caller waits separately for replicas to stop."""
    kubernetes_request(
        "PATCH",
        f"/apis/apps/v1/namespaces/{namespace}/deployments/{name}/scale",
        {"spec": {"replicas": replicas}},
    )


def wait_compactor_idle(namespace: str, name: str, timeout: int = 180) -> None:
    """Poll for zero desired, current and ready replicas; missing counts are treated as zero."""
    deadline = time.monotonic() + timeout
    path = f"/apis/apps/v1/namespaces/{namespace}/deployments/{name}"
    while True:
        deployment = kubernetes_request("GET", path)
        desired = nested_int(deployment, "spec", "replicas")
        ready = nested_int(deployment, "status", "readyReplicas")
        current = nested_int(deployment, "status", "replicas")
        if desired == 0 and ready == 0 and current == 0:
            return
        if time.monotonic() >= deadline:
            message = "compactor did not scale to zero"
            raise TimeoutError(message)
        time.sleep(2)


def default_runner(argv: list[str]) -> str:
    """Return command stdout, forwarding stderr and raising on a nonzero exit."""
    completed = subprocess.run(argv, check=False, text=True, capture_output=True)
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        raise subprocess.CalledProcessError(
            completed.returncode, argv, completed.stdout, completed.stderr
        )
    return completed.stdout


def disk_free_bytes(prometheus_url: str) -> int | None:
    """Return available bytes from a single usable query sample, or None if unknown."""
    query = (
        'max(node_filesystem_avail_bytes{job="node-exporter",mountpoint="/",fstype=~"ext4|xfs"}'
        " * on(instance) group_left(nodename) node_uname_info"
        '{job="node-exporter",nodename="socrat-1"})'
    )
    if os.environ.get("FIVE_SHARED") == "1":
        bucket = 'socrat_five_bucket_available_bytes{backing_node="socrat-0"}'
        query = f"{bucket} and (time() - timestamp({bucket}) < {FRESH_SAMPLE_SECONDS})"
    url = prometheus_url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": query})
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return None
    data = payload.get("data")
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, list) or len(result) != 1:
        return None
    try:
        available = int(float(result[0]["value"][1]))
    except (KeyError, ValueError, OverflowError, IndexError, TypeError):
        return None
    return available if available >= 0 else None


def list_blocks(config: str, thanos_bin: str, runner: Runner) -> list[Block]:
    """Compare full and unmarked bucket listings to recover deletion status."""
    common = [
        "--objstore.config-file=" + config,
        "-o",
        "json",
        "--timeout=2m",
        "--log.level=error",
    ]
    listed = runner([thanos_bin, "tools", "bucket", "ls", *common])
    unmarked = runner([thanos_bin, "tools", "bucket", "ls", *common, "--exclude-delete"])
    blocks = parse_ls(listed)
    apply_deletion_marks(blocks, [block_ulid(block) for block in parse_ls(unmarked)])
    return blocks


def command_code(result: object, label: str) -> None:
    """Accept text output or None from a runner; reject other results as command failures."""
    if isinstance(result, int) and result != 0:
        raise subprocess.CalledProcessError(result, label)
    if result is None:
        return
    if isinstance(result, str):
        return
    raise subprocess.CalledProcessError(1, label)


def mark_blocks(ulids: Iterable[str], config: str, thanos_bin: str, runner: Runner) -> None:
    """Request Thanos deletion marks without removing block objects directly."""
    for ulid in ulids:
        command_code(
            runner(
                [
                    thanos_bin,
                    "tools",
                    "bucket",
                    "mark",
                    "--id=" + ulid,
                    "--marker=deletion-mark.json",
                    "--details=cascade",
                    "--objstore.config-file=" + config,
                    "--log.level=error",
                ]
            ),
            ulid,
        )


def shelf_open(
    url: str,
    token: str,
    method: str,
    data: io.IOBase | bytes | None = None,
    timeout: int = 120,
) -> HTTPResponse:
    """Open a bearer-authenticated shelf request, supplying the length for file uploads."""
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if isinstance(data, io.IOBase):
        headers["Content-Length"] = str(os.fstat(data.fileno()).st_size)
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    response: HTTPResponse = urllib.request.urlopen(request, timeout=timeout)
    return response


def fetch_shelf(base: str, token: str) -> tuple[list[Block], bool]:
    """Return the inventory and a reachability flag so an empty shelf differs from a failed read."""
    if not base or not token:
        return [], False
    try:
        with shelf_open(base.rstrip("/") + "/v1/blocks", token, "GET") as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
        return [], False
    if not isinstance(payload, list):
        return [], False
    return payload, True


def upload_block(base: str, token: str, directory: str, ulid: str) -> None:
    """Stream the local block into shelf staging, then commit after all files were sent."""
    root = Path(directory) / ulid
    if not root.is_dir():
        raise FileNotFoundError(ulid)
    prefix = base.rstrip("/") + "/v1/blocks/" + ulid
    with shelf_open(prefix, token, "POST", b"") as response:
        response.read()
    for dirpath, _dirnames, filenames in os.walk(os.fspath(root)):
        for filename in filenames:
            entry = Path(dirpath) / filename
            relative = entry.relative_to(root).as_posix()
            with (
                entry.open("rb") as handle,
                shelf_open(
                    prefix + "/files/" + relative, token, "PUT", handle, timeout=600
                ) as response,
            ):
                response.read()
    with shelf_open(prefix + "/commit", token, "POST", b"") as response:
        response.read()


def mark_shelf(base: str, token: str, ulids: Iterable[str]) -> None:
    """Post deletion markers for the selected shelf blocks without removing their data."""
    for ulid in ulids:
        with shelf_open(
            base.rstrip("/") + "/v1/blocks/" + ulid + "/deletion-mark",
            token,
            "POST",
            b"{}",
        ) as response:
            response.read()


def read_token() -> str:
    """Read the shelf bearer token, or return an empty string if no token file is configured."""
    path = os.environ.get("SHELF_TOKEN_FILE", "")
    if not path:
        return ""
    return Path(path).read_text().strip()


def execute() -> int:
    """Pause compaction, copy blocks, then relist and replan before marking any source."""
    thanos_bin = os.environ.get("THANOS_BIN", "/usr/local/bin/thanos")
    namespace = os.environ.get("NAMESPACE", "cattle-monitoring-system")
    compactor = os.environ.get("COMPACTOR_NAME", "thanos-compactor")
    raw_config = os.environ["OBJSTORE_RAW"]
    raw_directory = os.environ.get("RAW_DIRECTORY", "/var/lib/socrat-thanos")
    five_url = os.environ.get("SHELF_FIVE_URL", "")
    hour_url = os.environ.get("SHELF_HOUR_URL", "")
    token = read_token()
    prometheus_url = os.environ["PROMETHEUS_URL"]

    scale_compactor(namespace, compactor, 0)
    try:
        wait_compactor_idle(namespace, compactor)
        raw_blocks = list_blocks(raw_config, thanos_bin, default_runner)
        five_blocks, five_reachable = fetch_shelf(five_url, token)
        hour_blocks, hour_reachable = fetch_shelf(hour_url, token)
        current = plan(
            raw_blocks,
            five_blocks,
            hour_blocks,
            int(time.time() * 1000),
            disk_free_bytes(prometheus_url),
            five_reachable=five_reachable,
            hour_reachable=hour_reachable,
        )
        if five_reachable:
            for ulid in current["copyFive"]:
                upload_block(five_url, token, raw_directory, ulid)
        if hour_reachable:
            for ulid in current["copyHour"]:
                upload_block(hour_url, token, raw_directory, ulid)
        five_blocks, five_reachable = fetch_shelf(five_url, token)
        hour_blocks, hour_reachable = fetch_shelf(hour_url, token)
        raw_blocks = list_blocks(raw_config, thanos_bin, default_runner)
        confirmed = plan(
            raw_blocks,
            five_blocks,
            hour_blocks,
            int(time.time() * 1000),
            disk_free_bytes(prometheus_url),
            five_reachable=five_reachable,
            hour_reachable=hour_reachable,
        )
        mark_blocks(
            confirmed["markRaw"] + confirmed["markFiveSource"] + confirmed["markHourSource"],
            raw_config,
            thanos_bin,
            default_runner,
        )
        if five_reachable:
            mark_shelf(five_url, token, confirmed["markFiveShelf"])
    finally:
        scale_compactor(namespace, compactor, 1)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Print a plan from stdin or run the cascade, translating stop signals to exits."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("plan", "run"):
        print("usage: cascade.py plan|run", file=sys.stderr)
        return 2
    if argv[0] == "plan":
        json.dump(load_plan(json.load(sys.stdin)), sys.stdout)
        sys.stdout.write("\n")
        return 0

    def stop(signum: int, _frame: FrameType | None) -> Never:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    return execute()


if __name__ == "__main__":
    sys.exit(main())
