"""Check that Grafana dashboards have non-empty descriptions."""

import argparse
import json
import subprocess
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
REMOTE_AUDIT = """
import concurrent.futures
import json
import subprocess

command = ['env', 'K3S_CONFIG_FILE=/dev/null', 'k3s', 'kubectl',
           '--kubeconfig', '/etc/rancher/k3s/k3s.yaml', 'get', '--raw']
base = ('/api/v1/namespaces/cattle-monitoring-system/services/'
        'http:kube-prometheus-stack-grafana:80/proxy/api/')

def get(path):
    return json.loads(subprocess.check_output(command + [base + path], timeout=60))

uids = [entry['uid'] for entry in get('search?limit=1000')
        if entry['type'] == 'dash-db']
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    dashboards = list(pool.map(lambda uid: get('dashboards/uid/' + uid)['dashboard'], uids))
print(json.dumps(dashboards))
"""


def panel_descriptions(dashboard: dict[str, object]) -> dict[str, str]:
    """Collect one panel description per non-layout dashboard panel."""
    result: dict[str, str] = {}
    for panel in cast("list[dict[str, object]]", dashboard.get("panels", [])):
        if panel.get("type") not in {"row", "text"}:
            result[cast("str", panel["id"])] = cast("str", panel.get("description", ""))
        result.update(panel_descriptions(panel))
    return result


def main() -> None:
    """Run the command-line entry point."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-host", default="socrat-0")
    args = parser.parse_args()
    catalog = ROOT / "deploy/monitoring/dashboard-descriptions/rancher-core.json"
    expected = json.loads(catalog.read_text())
    for path in sorted((ROOT / "charts/monitoring-k3s/dashboards").glob("*.json")):
        dashboard = json.loads(path.read_text())
        expected[dashboard["uid"]] = panel_descriptions(dashboard)
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", args.ssh_host, "python3", "-"],
        input=REMOTE_AUDIT,
        capture_output=True,
        text=True,
        timeout=180,
        check=True,
    )
    dashboards = cast("list[dict[str, object]]", json.loads(result.stdout))
    actual = {
        cast("str", dashboard["uid"]): panel_descriptions(dashboard) for dashboard in dashboards
    }
    if actual.keys() != expected.keys():
        message = f"Dashboard catalog differs: {sorted(actual.keys() ^ expected.keys())}"
        raise RuntimeError(message)
    total = 0
    for dashboard in dashboards:
        uid = cast("str", dashboard["uid"])
        if actual[uid] != expected[uid]:
            message = f"Descriptions differ from the repository: {dashboard['title']}"
            raise RuntimeError(message)
        for panel_id, description in actual[uid].items():
            if not description.strip():
                message = f"Missing description: {uid}, panel {panel_id}"
                raise RuntimeError(message)
        total += len(actual[uid])
    print(
        f"PASS: {total} panels across {len(dashboards)} dashboards "
        "have provisioned descriptions matching the repository"
    )


if __name__ == "__main__":
    main()
