"""Inventory telemetry signals across cluster monitors and container journals."""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "signal_preflight", ROOT / "scripts/otel-migration-preflight.py"
)
if SPEC is None or SPEC.loader is None:
    msg = "cannot load the shared migration preflight module"
    raise RuntimeError(msg)
PREFLIGHT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREFLIGHT)

EVIDENCE_FUTURE_TOLERANCE_SECONDS = 30
EVIDENCE_MAX_AGE_SECONDS = 900
JOURNAL_WINDOW_SECONDS = 600
MIN_LOG_LIMIT_BYTES = 1048576
MAX_LOG_LIMIT_MULTIPLE = 16

POD_PROBE = """import concurrent.futures, json, subprocess, urllib.parse
WINDOW = 600
LIMIT = 1048576
process = subprocess.run(['kubectl','get','pods','-A','-o','json'],capture_output=True,check=True)
pods = json.loads(process.stdout)['items']
sources = []
for pod in pods:
    meta, spec, status = pod['metadata'], pod['spec'], pod.get('status', {})
    status_keys = ('containerStatuses','initContainerStatuses','ephemeralContainerStatuses')
    statuses = {
        entry['name']: entry
        for key in status_keys
        for entry in status.get(key, [])
    }
    regular = spec.get('containers', [])
    initial = spec.get('initContainers', [])
    ephemeral = spec.get('ephemeralContainers', [])
    for container in regular + initial + ephemeral:
        observed = statuses.get(container['name'], {})
        state = next(
            (key for key in ('running', 'terminated', 'waiting')
             if key in observed.get('state', {})),
            'unknown')
        env = [
            entry['name'] for entry in container.get('env', [])
            if entry['name'].startswith(('OTEL_','JAEGER_','ZIPKIN_','TRACING_'))
        ]
        args = container.get('command', []) + container.get('args', [])
        tracing_words = ('otel','tracing','trace-endpoint','traces-endpoint')
        flags = sorted({
            argument.split('=')[0] for argument in args
            if argument.startswith('--')
            and any(word in argument.split('=')[0] for word in tracing_words)
        })
        annotations = sorted(
            key for key in meta.get('annotations', {})
            if key.startswith('instrumentation.opentelemetry.io/')
        )
        owner_kinds = sorted({owner['kind'] for owner in meta.get('ownerReferences', [])})
        sources.append({
            'namespace': meta['namespace'], 'pod': meta['name'],
            'container': container['name'], 'node': spec.get('nodeName'),
            'phase': status.get('phase'), 'image': container['image'],
            'containerState': state, 'restartCount': observed.get('restartCount', 0),
            'ephemeral': container in ephemeral,
            'ownerKinds': owner_kinds,
            'tracingEnvironmentNames': env, 'tracingArgumentNames': flags,
            'instrumentationAnnotationNames': annotations})
def measure(source):
    if source['phase'] not in ('Running','Succeeded','Failed'):
        return {**source,'measurementAvailable':False,'reason':'container-not-started'}
    keys = ('namespace','pod','container')
    ns, pod, container = [urllib.parse.quote(source[key],safe='') for key in keys]
    params = urllib.parse.urlencode(
        {'container':container,'sinceSeconds':WINDOW,
         'limitBytes':LIMIT,'timestamps':'true'})
    path = ('/api/v1/namespaces/' + ns + '/pods/' + pod + '/log?' + params)
    try:
        result = subprocess.run(
            ['kubectl','get','--raw',path],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20)
    except subprocess.TimeoutExpired:
        return {**source,'measurementAvailable':False,'reason':'api-timeout'}
    if result.returncode:
        return {**source,'measurementAvailable':False,'reason':'api-unavailable'}
    size = len(result.stdout)
    lines = result.stdout.count(b'\\n')
    return {**source,'measurementAvailable':True,'bytes':size,
            'lines':lines,'truncated':size>=LIMIT}
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
    measured = list(executor.map(measure, sources))
print(json.dumps({'windowSeconds':WINDOW,'limitBytesPerContainer':LIMIT,'sources':measured}))
"""

JOURNAL_PROBE = (
    (ROOT / "ansible/scripts/otel-journal-probe.py").read_text().split("\nif __name__", 1)[0]
    + """
paths=[]
for root in ('/var/log/journal','/run/log/journal'):
    try:
        paths.extend(Path(root).glob('*/system*.journal'))
    except OSError:
        pass
readable=bool(paths) and all(os.access(path,os.R_OK) for path in paths)
report={'systemJournalAccessVerified':False,'journalFileCount':len(paths),'windowSeconds':600}
if readable:
    counts = collect()
    verified = (counts['systemJournalReadSucceeded']
                and counts['invalidRecords'] == 0)
    report.update(
        systemJournalAccessVerified=verified,
        bytes=counts['serializedBytes'],
        lines=counts['records'],
        truncated=counts['truncated'])
else:
    report['reason']='system-journal-read-access-unverified'
print(json.dumps(report))
"""
)


def privileged_journals(directory: Path, now: "datetime | None" = None) -> "dict[str, object]":
    """Validate the controller-local privileged journal evidence snapshotted."""
    moment = datetime.now(UTC) if now is None else now
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or directory.stat().st_mode & 0o077
        or directory.stat().st_uid != os.getuid()
    ):
        msg = "Journal evidence directory must be private and not symlinked"
        raise ValueError(msg)
    reports: dict[str, object] = {}
    for node in ["socrat-0", "socrat-1", "socrat-2", "socrat-3"]:
        path = directory / (node + ".json")
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            msg = "Journal evidence files must be private regular files"
            raise ValueError(msg)
        if path.stat().st_uid != os.getuid():
            msg = "Journal evidence must belong to the controller user"
            raise ValueError(msg)
        report = json.loads(path.read_text())
        observed = datetime.fromisoformat(report["collectedAt"])
        age = (moment - observed).total_seconds()
        if (
            observed.tzinfo is None
            or age < -EVIDENCE_FUTURE_TOLERANCE_SECONDS
            or age > EVIDENCE_MAX_AGE_SECONDS
        ):
            msg = "Journal evidence is stale or has an invalid timestamp"
            raise ValueError(msg)
        for field in [
            "records",
            "serializedBytes",
            "messageBytes",
            "invalidRecords",
            "windowSeconds",
        ]:
            if type(report[field]) is not int or report[field] < 0:
                msg = "Journal counts must be nonnegative integers"
                raise ValueError(msg)
        if (
            report["schemaVersion"] != 1
            or report["windowSeconds"] != JOURNAL_WINDOW_SECONDS
            or report["invalidRecords"]
        ):
            msg = "Unsupported or incomplete journal measurement"
            raise ValueError(msg)
        if (
            report.get("rootAccessVerified") is not True
            or report.get("systemJournalReadSucceeded") is not True
            or report.get("truncated") is not False
            or report.get("rawLogBodiesPersisted") is not False
            or report.get("productionModified") is not False
        ):
            msg_0 = (
                "Journal evidence does not establish a complete privileged read-only measurement"
            )
            raise ValueError(msg_0)
        reports[node] = {
            "systemJournalAccessVerified": True,
            "rootAccessVerified": True,
            "collectedAt": report["collectedAt"],
            "windowSeconds": report["windowSeconds"],
            "bytes": report["serializedBytes"],
            "messageBytes": report["messageBytes"],
            "lines": report["records"],
            "truncated": False,
        }
    return reports


def summarize(pods: "dict[str, object]", journals: "dict[str, object]") -> "dict[str, object]":
    """Combine the container log measurements and privileged journal evidence."""
    sources = cast("list[dict[str, object]]", pods["sources"])
    measured = [source for source in sources if source.get("measurementAvailable")]
    truncated = [source for source in measured if source["truncated"]]
    missing = [source for source in sources if not source.get("measurementAvailable")]
    window = cast("int", pods["windowSeconds"])
    if window <= 0:
        msg = "Measurement window must be positive"
        raise ValueError(msg)
    total_bytes = sum(int(cast("int", source["bytes"])) for source in measured)
    active = [source for source in sources if source.get("containerState") == "running"]
    active_missing = [source for source in active if not source.get("measurementAvailable")]
    active_truncated = [source for source in active if source.get("truncated")]
    state_unknown = [
        source for source in sources if source.get("containerState", "unknown") == "unknown"
    ]
    return {
        "schemaVersion": 1,
        "collectedAt": datetime.now(UTC).isoformat(),
        "productionModified": False,
        "rawLogBodiesPersisted": False,
        "windowSeconds": window,
        "containerSourceCount": len(sources),
        "measuredContainerCount": len(measured),
        "truncatedContainerCount": len(truncated),
        "unavailableContainerCount": len(missing),
        "observedContainerLogBytes": total_bytes,
        "activeContainerCount": len(active),
        "activeUnavailableContainerCount": len(active_missing),
        "activeTruncatedContainerCount": len(active_truncated),
        "containerStateUnknownCount": len(state_unknown),
        "activeLogAPIsReadable": bool(active)
        and not active_missing
        and not active_truncated
        and not state_unknown,
        "observedContainerBytesPerSecond": total_bytes / window,
        "logRatesComplete": False,
        "countsAreLowerBounds": True,
        "observedSourcesReadable": not truncated
        and not missing
        and bool(sources)
        and set(journals) == {"socrat-0", "socrat-1", "socrat-2", "socrat-3"}
        and all(
            bool(cast("dict[str, object]", item)["systemJournalAccessVerified"])
            for item in journals.values()
        ),
        "diskProjectionVerified": False,
        "traceRateMeasured": False,
        "tracingConfigurationIsOnlyAHint": True,
        "sources": sources,
        "journals": journals,
        "limitations": [
            "Ten-minute byte counts are observations, not peak rates "
            "or a retention-capacity approval.",
            "API timestamps are included; CRI framing, multiline handling, "
            "indexes, WALs and queues need separate budgeting.",
            "Environment and flag names do not prove SDK instrumentation or trace delivery.",
            "Unprovisioned host logs, rotated files and previous container "
            "incarnations are not fully accounted for.",
            "Sensitive historical logs must not be imported into Loki; "
            "no raw log bodies are saved by this tool.",
        ],
    }


def _validated_limit(value: int) -> int:
    """Reject log inspection caps outside the reviewed 1..16 MiB window."""
    if not MIN_LOG_LIMIT_BYTES <= value <= MAX_LOG_LIMIT_MULTIPLE * MIN_LOG_LIMIT_BYTES:
        msg = "Log inspection cap must be between 1 and 16 MiB per container"
        raise ValueError(msg)
    return value


def main() -> int | None:
    """Run the signal inventory against the live cluster and journal evidence."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-host", default="socrat-0")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--journal-inspection-directory", type=Path)
    parser.add_argument("--limit-bytes-per-container", type=int, default=1048576)
    args = parser.parse_args()
    try:
        limit = _validated_limit(args.limit_bytes_per_container)
        probe = POD_PROBE.replace("LIMIT = 1048576", "LIMIT = " + str(limit))
        pods = PREFLIGHT.remote(args.ssh_host, ["python3", "-c", probe])
        journals = (
            privileged_journals(args.journal_inspection_directory)
            if args.journal_inspection_directory
            else {
                node: PREFLIGHT.remote(node, ["python3", "-c", JOURNAL_PROBE])
                for node in ["socrat-0", "socrat-1", "socrat-2", "socrat-3"]
            }
        )
        report = summarize(pods, journals)
        PREFLIGHT.save(args.output, report)
        print(
            json.dumps(
                {
                    key: report[key]
                    for key in (
                        "containerSourceCount",
                        "measuredContainerCount",
                        "truncatedContainerCount",
                        "unavailableContainerCount",
                        "observedContainerBytesPerSecond",
                        "logRatesComplete",
                        "traceRateMeasured",
                    )
                },
                indent=2,
            )
        )
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
