"""Exercise the worker role's real reachability task against a loopback-only listener."""

import json
import socket
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def main() -> None:
    """Prove the worker role's guard always precedes its real reachability probe."""
    tasks = yaml.safe_load((ROOT / "ansible/roles/k3s_worker/tasks/main.yml").read_text())
    (probe,) = [
        t for t in tasks if t.get("name") == "Verify the API is reachable through WireGuard"
    ]
    (guard,) = [
        t for t in tasks if t.get("name") == "Require an unambiguous HTTPS registration authority"
    ]
    assert tasks.index(guard) < tasks.index(probe)
    wait = probe["ansible.builtin.wait_for"]
    with socket.socket() as listener, tempfile.TemporaryDirectory() as work:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        play = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {"k3s_worker_server": f"https://127.0.0.1:{port}"},
                "tasks": [
                    {
                        "name": "Verify effective endpoint authority",
                        "ansible.builtin.assert": {
                            "that": [
                                "configured_host == expected_host",
                                "configured_port | int == expected_port",
                            ]
                        },
                        "vars": {
                            "configured_host": wait["host"],
                            "configured_port": wait["port"],
                            "k3s_worker_server": "{{ item.url }}",
                            "expected_host": "{{ item.host }}",
                            "expected_port": "{{ item.port }}",
                        },
                        "loop": [
                            {
                                "url": "https://10.250.0.1:6443",
                                "host": "10.250.0.1",
                                "port": 6443,
                            },
                            {
                                "url": "https://api.socrat.alchemmist.xyz:16443",
                                "host": "api.socrat.alchemmist.xyz",
                                "port": 16443,
                            },
                            {
                                "url": "https://api.socrat.alchemmist.xyz",
                                "host": "api.socrat.alchemmist.xyz",
                                "port": 443,
                            },
                        ],
                    },
                    dict(
                        guard,
                        loop=[
                            "https://10.250.0.1:6443",
                            "https://api.socrat.alchemmist.xyz:16443",
                            "https://api.socrat.alchemmist.xyz",
                        ],
                        vars={"k3s_worker_server": "{{ item }}"},
                    ),
                    *[
                        {
                            "vars": {"k3s_worker_server": url},
                            "block": [
                                guard,
                                {
                                    "name": "Unexpected registration URL acceptance",
                                    "ansible.builtin.fail": {
                                        "msg": "guard accepted invalid fixture"
                                    },
                                },
                            ],
                            "rescue": [
                                {
                                    "ansible.builtin.assert": {
                                        "that": [
                                            "ansible_failed_task.name == "
                                            "'Require an unambiguous HTTPS registration authority'"
                                        ]
                                    }
                                }
                            ],
                        }
                        for url in (
                            "http://node:16443",
                            "https://fixture@node:16443",
                            "https://node:0",
                            "https://node:65536",
                            "https://node:abc",
                            "https://node/path",
                            "https://node?q=x",
                            "https://node#fragment",
                        )
                    ],
                    guard,
                    probe,
                ],
            }
        ]
        path = Path(work) / "play.json"
        path.write_text(json.dumps(play))
        subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(path)],
            check=True,
            timeout=50,
            cwd=work,
        )


if __name__ == "__main__":
    main()
