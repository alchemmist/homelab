"""Reconcile public Wishlist pull requests with immutable beta manifests through Kosm."""
import json
import re
import ssl
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

NS = 'wishlist-beta'
REPO = 'alchemmist/wishlist'
HARBOR = 'harbor.socrat.alchemmist.xyz'
SA = Path('/var/run/secrets/kubernetes.io/serviceaccount')
API = 'https://kubernetes.default.svc/apis/platform.kosm.io/v1alpha1/namespaces/wishlist-beta/kosmservices'


def fetch(url, headers=None, method='GET', body=None, context=None):
    req = Request(url, method=method, headers=headers or {}, data=json.dumps(body).encode() if body is not None else None)
    with urlopen(req, timeout=20, context=context) as response:
        return response.headers if method == 'HEAD' else json.load(response)


def kube(path='', method='GET', body=None):
    headers = {'Authorization': 'Bearer ' + (SA/'token').read_text(), 'Content-Type': 'application/merge-patch+json' if method == 'PATCH' else 'application/json'}
    return fetch(API + path, headers, method, body, ssl.create_default_context(cafile=str(SA/'ca.crt')))


def image(name, sha):
    auth = json.loads(Path('/registry/.dockerconfigjson').read_text())['auths'][HARBOR]['auth']
    repo = NS + '/' + name
    token = fetch(f'https://{HARBOR}/service/token?service=harbor-registry&scope=repository:{repo}:pull', {'Authorization': 'Basic ' + auth})['token']
    headers = {'Authorization': 'Bearer ' + token, 'Accept': ', '.join(['application/vnd.oci.image.index.v1+json', 'application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.list.v2+json', 'application/vnd.docker.distribution.manifest.v2+json'])}
    try:
        digest = fetch(f'https://{HARBOR}/v2/{repo}/manifests/{sha}', headers, 'HEAD')['Docker-Content-Digest']
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not re.fullmatch('sha256:[0-9a-f]{64}', digest or ''):
        raise ValueError('Missing immutable registry digest')
    return f'{HARBOR}/{repo}@{digest}'


def reconcile():
    existing = {x['metadata']['name']: x for x in kube()['items'] if re.fullmatch(r'wishlist-pr-[1-9][0-9]*', x['metadata']['name'])}
    opened = set()
    page = 1
    while True:
        prs = fetch(f'https://api.github.com/repos/{REPO}/pulls?state=open&per_page=100&page={page}')
        for pr in prs:
            name = 'wishlist-pr-' + str(int(pr['number']))
            opened.add(name)
            if pr['draft'] or (pr['head']['repo'] or {}).get('full_name') != REPO:
                continue
            sha = pr['head']['sha']
            if not re.fullmatch('[0-9a-f]{40}', sha):
                raise ValueError('Invalid head SHA')
            ref = image(name, sha)
            if not ref:
                continue
            obj = {'apiVersion':'platform.kosm.io/v1alpha1','kind':'KosmService','metadata':{'name':name,'annotations':{'wishlist.alchemmist.xyz/head-sha':sha}},'spec':{'image':ref,'port':8000}}
            if name not in existing:
                kube('', 'POST', obj)
            elif existing[name]['spec'] != obj['spec']:
                kube('/'+name,'PATCH',obj)
        if len(prs) < 100:
            break
        page += 1
    for name in existing.keys() - opened:
        pr = fetch(f'https://api.github.com/repos/{REPO}/pulls/{name.split("-")[-1]}')
        if pr['state'] == 'closed' and pr['base']['repo']['full_name'] == REPO:
            kube('/'+name, 'DELETE', {'preconditions':{'uid':existing[name]['metadata']['uid']}})


if __name__ == '__main__':
    reconcile()
