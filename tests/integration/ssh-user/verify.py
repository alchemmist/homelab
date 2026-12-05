#!/usr/bin/env python3
"""Opt-in real Ansible/OpenSSH acceptance on two disposable Linux containers.

Uses an ALREADY RUNNING Docker-compatible engine, never starts a VM, mounts a
host directory, publishes a port, contacts cluster nodes or reads personal keys.
Private test keys and containers are removed in finally/TemporaryDirectory.
"""

import json
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "homelab-ssh-user-fixture:local"
USER = "ssh_fixture"
FIRST_KEY = 1
SECOND_KEY = 2
EXPECTED_RECAPS = 2
EXPECTED_KEY_LINES = 2
REJECTED_PLAYBOOK_EXIT = 2
CHANGED_NONE_MARK = "0"
NO_CHANGES_RECAP = {CHANGED_NONE_MARK}
BUILD_TIMEOUT_SECONDS = 300
COMMAND_TIMEOUT_SECONDS = 180
HOST_KEY_WAIT_ATTEMPTS = 30
HOST_KEY_WAIT_SECONDS = 0.1
CONTAINER_TMP_DIR = str(Path("/") / "tmp" / "ssh-fixture")
CONTAINER_KEY_PATH = str(Path("/") / "tmp" / "ssh-fixture" / "key")
CONTAINER_KNOWN_HOSTS = str(Path("/") / "tmp" / "ssh-fixture" / "known_hosts")
SENTINEL_DIR = str(Path("/") / "tmp" / "ssh-path-sentinel")
SUCCESS_BANNER = (
    "PASS: two Linux nodes; check-mode no account/key changes; create/login; "
    "repeat changed=0; additive key preservation; existing options preserved; "
    "missing key/account repaired; sudo group/direct grants, symlinks and "
    "inventory conflicts rejected before key writes."
)


def run(
    args: "list[str]",
    *,
    expected: int = 0,
    timeout: int = COMMAND_TIMEOUT_SECONDS,
    cwd: "Path | None" = None,
    input_text: "str | None" = None,
) -> str:
    """Run one fixture command, assert its exit status, return captured stdout."""
    p = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        cwd=cwd,
        input=input_text,
    )
    if p.returncode != expected:
        # Fixture output contains public data only, but keep it private to avoid
        # copying verbose Ansible/module output into unrelated transcripts.
        raise RuntimeError(
            "Fixture command failed: "
            + args[0]
            + "; exit="
            + str(p.returncode)
            + "\n"
            + p.stdout[-2500:]
            + p.stderr[-1000:]
        )
    return p.stdout


def execute(container: str, *args: str) -> str:
    """Run one command inside a running fixture container."""
    return run(["docker", "exec", container, *args])


def fixture_public_key(key_dir: Path, key: int = FIRST_KEY) -> Path:
    """Build the fixture public key path for the given key number."""
    return key_dir / ("key" + str(key) + ".pub")


def play(
    inventory: Path,
    public_key_file: Path,
    *,
    check_mode: bool = False,
    expected: int = 0,
    name: str = USER,
) -> str:
    """Apply the ssh-user playbook with the chosen fixture option set."""
    return run(
        [
            "ansible-playbook",
            "-i",
            str(inventory),
            "playbooks/ssh-user.yml",
            "-e",
            "ssh_username=" + name,
            "-e",
            "ssh_public_key_file=" + str(public_key_file),
        ]
        + (["--check"] if check_mode else []),
        expected=expected,
        cwd=ROOT / "ansible",
    )


def login(container: str, key_dir: Path, key: int = FIRST_KEY) -> None:
    """Log into the container over SSH with the fixture key and verify the uid."""
    execute(container, "mkdir", "-p", CONTAINER_TMP_DIR)
    run(
        [
            "docker",
            "cp",
            str(key_dir / ("key" + str(key))),
            container + ":" + CONTAINER_KEY_PATH,
        ]
    )
    execute(container, "chmod", "600", CONTAINER_KEY_PATH)
    public = execute(container, "cat", "/etc/ssh/ssh_host_ed25519_key.pub").split()
    known = "[127.0.0.1]:2222 " + " ".join(public[:2]) + "\n"
    run(
        [
            "docker",
            "exec",
            "-i",
            container,
            "sh",
            "-c",
            "cat > " + CONTAINER_KNOWN_HOSTS,
        ],
        input_text=known,
    )
    result = execute(
        container,
        "ssh",
        "-i",
        CONTAINER_KEY_PATH,
        "-p",
        "2222",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UserKnownHostsFile=" + CONTAINER_KNOWN_HOSTS,
        "-o",
        "HostKeyAlgorithms=ssh-ed25519",
        "-o",
        "ConnectTimeout=5",
        USER + "@127.0.0.1",
        "id",
        "-un",
    )
    assert result.strip() == USER


def write_fixture_keys(key_dir: Path) -> None:
    """Generate the two disposable ed25519 key pairs used by the scenario."""
    for number in (FIRST_KEY, SECOND_KEY):
        run(
            [
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-f",
                str(key_dir / ("key" + str(number))),
            ]
        )


def start_fixture_containers(containers: "list[str]") -> "dict[str, dict[str, object]]":
    """Start both network-isolated fixture containers and build their inventory."""
    for suffix in ("a", "b"):
        name = "homelab-ssh-fixture-" + uuid.uuid4().hex[:10] + "-" + suffix
        run(["docker", "run", "-d", "--network=none", "--name", name, IMAGE])
        containers.append(name)
    return {
        name: {
            "ansible_host": name,
            "ansible_connection": "community.docker.docker",
            "ansible_user": "root",
            "ansible_become": True,
            "ansible_python_interpreter": "/usr/bin/python3",
        }
        for name in containers
    }


def wait_for_host_keys(containers: "list[str]") -> None:
    """Wait for sshd host keys; not an infrastructure-outage sleep/poll."""
    for container in containers:
        for _ in range(HOST_KEY_WAIT_ATTEMPTS):
            p = subprocess.run(
                [
                    "docker",
                    "exec",
                    container,
                    "test",
                    "-f",
                    "/etc/ssh/ssh_host_ed25519_key.pub",
                ],
                capture_output=True,
                check=False,
            )
            if p.returncode == 0:
                break
            time.sleep(HOST_KEY_WAIT_SECONDS)


def check_mode_creates_nothing(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Check mode must not create the account on any node."""
    play(inventory, fixture_public_key(key_dir), check_mode=True)
    for container in containers:
        p = subprocess.run(
            ["docker", "exec", container, "id", USER],
            capture_output=True,
            check=False,
        )
        assert p.returncode != 0, "check mode created an account"
    play(inventory, fixture_public_key(key_dir))


def reapply_is_idempotent(inventory: Path, key_dir: Path) -> None:
    """Repeated apply is really idempotent on BOTH nodes."""
    result = play(inventory, fixture_public_key(key_dir))
    recaps = re.findall(r"changed=(\d+)", result)
    assert len(recaps) == EXPECTED_RECAPS, "repeat apply hosts were not both visited"
    assert set(recaps) == NO_CHANGES_RECAP, "repeat apply was not idempotent"


def second_key_is_additive(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Verify a second key is additive: both keys authorize without losing the first."""
    play(inventory, fixture_public_key(key_dir, SECOND_KEY))
    for container in containers:
        login(container, key_dir, FIRST_KEY)
        login(container, key_dir, SECOND_KEY)
        assert (
            len(execute(container, "cat", "/home/" + USER + "/.ssh/authorized_keys").splitlines())
            == EXPECTED_KEY_LINES
        )


def restricted_options_are_preserved(
    inventory: Path, key_dir: Path, containers: "list[str]"
) -> None:
    """Preserve existing options for an already-present key."""
    first = (key_dir / "key1.pub").read_text().split()
    second = (key_dir / "key2.pub").read_text().split()
    restricted = "no-agent-forwarding " + " ".join(first[:2]) + "\n" + " ".join(second[:2]) + "\n"
    run(
        [
            "docker",
            "exec",
            "-i",
            containers[0],
            "sh",
            "-c",
            "cat > /home/" + USER + "/.ssh/authorized_keys",
        ],
        input_text=restricted,
    )
    play(inventory, fixture_public_key(key_dir))
    assert execute(containers[0], "cat", "/home/" + USER + "/.ssh/authorized_keys").startswith(
        "no-agent-forwarding "
    )


def missing_key_is_repaired(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Verify a key missing on exactly one node is repaired, not skipped by username."""
    execute(containers[1], "rm", "/home/" + USER + "/.ssh/authorized_keys")
    play(inventory, fixture_public_key(key_dir))
    for container in containers:
        login(container, key_dir, FIRST_KEY)
    assert (
        len(execute(containers[0], "cat", "/home/" + USER + "/.ssh/authorized_keys").splitlines())
        == EXPECTED_KEY_LINES
    )


def missing_account_is_recreated(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Verify an account missing on one node is recreated without touching the other."""
    execute(containers[1], "userdel", "-r", USER)
    play(inventory, fixture_public_key(key_dir))
    for container in containers:
        login(container, key_dir, FIRST_KEY)


def _assert_no_authorized_keys(container: str, user: str) -> None:
    p = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "test",
            "-e",
            "/home/" + user + "/.ssh/authorized_keys",
        ],
        capture_output=True,
        check=False,
    )
    assert p.returncode != 0


def privileged_user_is_rejected(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Reject a privileged existing user BEFORE adding keys anywhere."""
    execute(containers[0], "useradd", "-m", "-G", "sudo", "priv_fixture")
    execute(containers[1], "useradd", "-m", "priv_fixture")
    play(
        inventory,
        fixture_public_key(key_dir),
        name="priv_fixture",
        expected=REJECTED_PLAYBOOK_EXIT,
    )
    for container in containers:
        _assert_no_authorized_keys(container, "priv_fixture")


def direct_sudoers_is_rejected(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Direct sudoers grants are rejected too, not just sudo-group membership."""
    for container in containers:
        execute(container, "useradd", "-m", "direct_priv_fixture")
    run(
        [
            "docker",
            "exec",
            "-i",
            containers[0],
            "sh",
            "-c",
            "cat > /etc/sudoers.d/fixture",
        ],
        input_text="direct_priv_fixture ALL=(root) NOPASSWD: /usr/bin/true\n",
    )
    play(
        inventory,
        fixture_public_key(key_dir),
        name="direct_priv_fixture",
        expected=REJECTED_PLAYBOOK_EXIT,
    )
    for container in containers:
        _assert_no_authorized_keys(container, "direct_priv_fixture")


def symlinked_ssh_dir_is_rejected(inventory: Path, key_dir: Path, containers: "list[str]") -> None:
    """Reject a symlinked ssh dir on one node before any key writes."""
    for container in containers:
        execute(container, "useradd", "-m", "link_fixture")
    execute(containers[0], "mkdir", SENTINEL_DIR)
    execute(
        containers[0],
        "ln",
        "-s",
        SENTINEL_DIR,
        "/home/link_fixture/.ssh",
    )
    play(
        inventory,
        fixture_public_key(key_dir),
        name="link_fixture",
        expected=REJECTED_PLAYBOOK_EXIT,
    )
    for container in containers:
        _assert_no_authorized_keys(container, "link_fixture")


def inventory_authority_is_preserved(
    inventory: Path,
    key_dir: Path,
    containers: "list[str]",
    hosts: "dict[str, dict[str, object]]",
) -> None:
    """Existing inventory remains authoritative for inventory-managed accounts."""
    before = [execute(c, "cat", "/home/" + USER + "/.ssh/authorized_keys") for c in containers]
    for entry in hosts.values():
        entry["homelab_users"] = [
            {
                "name": USER,
                "state": "present",
                "authorized_keys": [fixture_public_key(key_dir).read_text().strip()],
                "hosts": containers,
            }
        ]
    inventory.write_text(json.dumps({"all": {"children": {"Socrat": {"hosts": hosts}}}}))
    play(inventory, fixture_public_key(key_dir))
    play(
        inventory,
        fixture_public_key(key_dir, SECOND_KEY),
        expected=REJECTED_PLAYBOOK_EXIT,
    )
    assert [
        execute(c, "cat", "/home/" + USER + "/.ssh/authorized_keys") for c in containers
    ] == before


def main() -> None:
    """Run the full two-node ssh-user acceptance scenario end to end."""
    run(["docker", "info", "--format", "{{.ServerVersion}}"])
    run(
        ["docker", "build", "-q", "-t", IMAGE, str(Path(__file__).parent)],
        timeout=BUILD_TIMEOUT_SECONDS,
    )
    containers: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="homelab-ssh-user-") as folder:
            d = Path(folder)
            write_fixture_keys(d)
            hosts = start_fixture_containers(containers)
            inventory = d / "inventory.json"
            inventory.write_text(json.dumps({"all": {"children": {"Socrat": {"hosts": hosts}}}}))
            wait_for_host_keys(containers)
            check_mode_creates_nothing(inventory, d, containers)
            for container in containers:
                login(container, d, FIRST_KEY)
            reapply_is_idempotent(inventory, d)
            second_key_is_additive(inventory, d, containers)
            restricted_options_are_preserved(inventory, d, containers)
            missing_key_is_repaired(inventory, d, containers)
            missing_account_is_recreated(inventory, d, containers)
            privileged_user_is_rejected(inventory, d, containers)
            direct_sudoers_is_rejected(inventory, d, containers)
            symlinked_ssh_dir_is_rejected(inventory, d, containers)
            inventory_authority_is_preserved(inventory, d, containers, hosts)
            sys.stdout.write(SUCCESS_BANNER + "\n")
    finally:
        for container in containers:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, check=False)


if __name__ == "__main__":
    main()
