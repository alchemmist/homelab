"""Lint Git blobs without checking out or executing repository content."""

import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from yamllint import linter
from yamllint.config import YamlLintConfig

MAX_REPORTED_PER_FILE = 3
RULES = YamlLintConfig(file=str(Path(__file__).with_name("yamllint.yaml")))


def check(entry: tuple[str, str]) -> int:
    """Report locations only; never log source lines."""
    oid, path = entry
    data = subprocess.check_output(["git", "cat-file", "blob", oid])
    errors = 0
    for issue in linter.run(data.decode(), RULES, filepath=path):
        if errors < MAX_REPORTED_PER_FILE:
            print(f"{path!r}:{issue.line}:{issue.column}: {issue.rule or 'syntax'}")
        errors += 1
    return errors


def main() -> int:
    """Check regular YAML blobs with the same template exclusions as CI."""
    listing = subprocess.check_output(["git", "ls-tree", "-rz", sys.argv[1]])
    vendors = json.loads(
        subprocess.check_output(
            ["git", "cat-file", "blob", f"{sys.argv[1]}:deploy/contracts/vendors.json"]
        )
    )
    exclusions = tuple(tree["path"].strip("/") + "/" for tree in vendors["trees"])
    entries = []
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, name = record.split(b"\t", 1)
        mode, _, oid = meta.split()
        path = name.decode()
        if path.startswith(exclusions):
            continue
        if (
            mode.startswith(b"100")
            and path.endswith((".yaml", ".yml"))
            and "/templates/" not in path
        ):
            entries.append((oid.decode(), path))
    if not entries:
        msg = "No YAML files found"
        raise RuntimeError(msg)
    with ProcessPoolExecutor(max_workers=12) as pool:
        errors = sum(pool.map(check, entries))
    print(f"files={len(entries)} findings={errors}")
    return 3 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
