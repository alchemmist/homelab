"""Offline combined chart socket fence; no deployment or readiness claim."""
from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[2]


def render(chart, settings=()):
    command = ['helm', 'template', chart, str(ROOT / 'charts' / chart),
               '--namespace', chart, '-f', str(ROOT / 'charts' / chart / 'values.yaml')]
    for setting in settings:
        command += ['--set', setting]
    return [doc for doc in yaml.safe_load_all(subprocess.run(
        command, check=True, capture_output=True, text=True).stdout) if doc]


def check(documents, legacy_replicas):
    """Only the explicitly retained legacy template may declare host networking."""
    legacy = []
    for doc in documents:
        spec = doc.get('spec', {})
        if doc['kind'] == 'Service':
            if (spec.get('type', 'ClusterIP') != 'ClusterIP' or
                    spec.get('externalIPs') or spec.get('loadBalancerIP') or
                    any(p.get('nodePort') for p in spec.get('ports', []))):
                raise ValueError('public Service')
        pod = spec.get('template', {}).get('spec')
        if doc['kind'] == 'Pod':
            pod = spec
        if pod is None:
            continue
        is_legacy = (doc['kind'] == 'Deployment' and
                     doc['metadata'].get('namespace') == 'vpn-transit' and
                     doc['metadata']['name'] == 'vpn-transit')
        if is_legacy:
            legacy.append(doc)
            if spec.get('replicas', 1) != legacy_replicas or pod.get('hostNetwork') is not True:
                raise ValueError('legacy fence changed')
        elif pod.get('hostNetwork'):
            raise ValueError('unexpected host network')
        for container in pod.get('containers', []) + pod.get('initContainers', []):
            if any(p.get('hostPort', 0) for p in container.get('ports', [])):
                raise ValueError('unexpected host port')
    if len(legacy) != 1:
        raise ValueError('missing or duplicate legacy owner')


def main():
    for vpn, traefik, replicas in [
        ((), (), 1),
        (('podRehearsal=true',), ('rehearsal=true',), 1),
        (('podRehearsal=true', 'legacyPortOwner=parked'), ('rehearsal=true',), 0),
    ]:
        check(render('vpn-transit', vpn) + render('traefik-moscow', traefik), replicas)
    print('Moscow pair render fence passed (offline only)')


if __name__ == '__main__':
    main()
