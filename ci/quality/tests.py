"""Run an explicit reviewed suite; Linux CI has loopback-only network and no SSH agent.

A failed setup must never admit yesterday's report: the suite's JUnit
XML is unlinked before the run.
"""

from __future__ import annotations

import argparse
import getpass
import os
import platform
import subprocess
import sys
from pathlib import Path

from ci.quality import install_collections

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    """Run exactly one reviewed suite under a sanitized, network-limited harness.

    On Darwin the sandbox policy applies to pytest and every child,
    allowing only loopback IP sockets; ansible-core's controller hosts
    its local worker RPC API on an AF_UNIX socket under TMPDIR
    (https://github.com/ansible/ansible/issues/87031), and Unix-domain
    sockets are local IPC only, so they are allowed unconditionally.
    On Linux the isolation removes external interfaces and routes,
    which prevents accidents, not hostile code with runner sudo.

    The fast and medium suites get a 600s wall budget: the medium suite
    measures around 240s on a cold laptop, and the previous 240s budget
    turned ordinary scheduler jitter into a suite timeout instead of a
    test result. A suite that still exceeds budget exits with the
    harness-failure code 2 and a one-line reason, never a traceback;
    the JUnit report stays unlinked, so a timeout admits no result.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("fast", "medium", "cluster"))
    parser.add_argument("--isolate-network", action="store_true")
    args = parser.parse_args()
    output = ROOT / f"reports/tests-{args.suite}.xml"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(("AWS_", "AZURE_", "GOOGLE_", "SSH_")) or key in {
            "KUBECONFIG",
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "SPI_SORT_FIXTURE",
            "QUALITY_SYNTHETIC_SPI_SORT",
        }:
            env.pop(key)
    env["KUBECONFIG"] = "/dev/null"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.suite == "medium":
        if env.get("GITHUB_ACTIONS") == "true":
            install_collections.main()
        env["ANSIBLE_COLLECTIONS_PATH"] = str(ROOT / ".quality-tools/collections")
    argv = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-o",
        "junit_family=xunit2",
        "--junitxml=" + str(output),
        f"tests/{args.suite}",
    ]
    if args.isolate_network and platform.system() == "Darwin":
        policy = (
            "(version 1)(allow default)(deny network*)"
            '(allow network-outbound (remote ip "localhost:*"))'
            '(allow network-bind network-inbound (local ip "localhost:*"))'
            "(allow network-outbound (remote unix-socket))"
            "(allow network-bind (local unix-socket))"
        )
        argv = ["/usr/bin/sandbox-exec", "-p", policy, *argv]
    elif args.isolate_network and platform.system() == "Linux":
        argv = [
            "sudo",
            "-n",
            "unshare",
            "--net",
            "--",
            "sh",
            "-c",
            'ip link set lo up && exec "$@"',
            "quality-tests",
            "runuser",
            "-u",
            getpass.getuser(),
            "--",
            "env",
            "PATH=" + env["PATH"],
            "KUBECONFIG=/dev/null",
            "PYTHONDONTWRITEBYTECODE=1",
            *(
                ["ANSIBLE_COLLECTIONS_PATH=" + env["ANSIBLE_COLLECTIONS_PATH"]]
                if args.suite == "medium"
                else []
            ),
            *(["QUALITY_SYNTHETIC_SPI_SORT=1"] if args.suite == "fast" else []),
            *argv,
        ]
    elif args.isolate_network:
        msg = "No loopback-only isolation available for this platform"
        raise ValueError(msg)
    try:
        return subprocess.run(
            argv, cwd=ROOT, env=env, check=False, timeout=840 if args.suite == "cluster" else 600
        ).returncode
    except subprocess.TimeoutExpired:
        print(
            f"{args.suite}: suite exceeded its wall budget; the unlinked JUnit report "
            "admits no result",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
