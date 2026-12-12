"""Run only the socket inventory using existing operator SSH pins and inventory routes."""

import json
import shlex
import subprocess as sp
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOSTS = {
    "socrat-0": "[socrat.alchemmist.xyz]:2222",
    "socrat-4": "[91.189.82.238]:2222",
    "socrat-2": "[socrat.alchemmist.xyz]:2224",
}


def trust_files(host: str, expected: str) -> tuple[str, str]:
    """Require a user pin while preserving the operator's full trust and revocation lists."""
    settings = dict(
        line.split(" ", 1)
        for line in sp.check_output(["ssh", "-G", host], text=True).splitlines()
        if " " in line
    )
    alias = settings.get("hostkeyalias") or f"[{settings['hostname']}]:{settings['port']}"
    if alias != expected:
        msg = f"{host}: unexpected SSH identity"
        raise ValueError(msg)
    for name in shlex.split(settings["userknownhostsfile"]):
        path = Path(name).expanduser()
        if (
            path.is_file()
            and sp.run(
                ["ssh-keygen", "-F", alias, "-f", path], stdout=sp.DEVNULL, check=False
            ).returncode
            == 0
        ):
            return settings["userknownhostsfile"], settings["globalknownhostsfile"]
    msg = f"{host}: no existing operator pin"
    raise ValueError(msg)


def main() -> None:
    """Verify every regional pin before issuing any inventory play."""
    pins = {host: trust_files(host, alias) for host, alias in HOSTS.items()}
    for host, alias in HOSTS.items():
        args = shlex.join(
            [
                "-o",
                "ControlMaster=no",
                "-o",
                "ControlPath=none",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "UpdateHostKeys=no",
                "-o",
                "ForwardAgent=no",
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "ProxyJump=none",
                "-o",
                f"HostKeyAlias={alias}",
                "-o",
                f"UserKnownHostsFile={pins[host][0]}",
                "-o",
                f"GlobalKnownHostsFile={pins[host][1]}",
                "-o",
                "ConnectTimeout=5",
            ]
        )
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as f:
            json.dump({"ansible_ssh_args": args, "ansible_ssh_common_args": ""}, f)
            f.flush()
            sp.run(
                [
                    "ansible-playbook",
                    "-i",
                    "inventory/hosts.yml",
                    "--limit",
                    host,
                    "--check",
                    "-e",
                    "@" + f.name,
                    "../scripts/private-api-listener-inventory.yml",
                ],
                cwd=ROOT / "ansible",
                timeout=50,
                check=True,
            )


if __name__ == "__main__":
    main()
