"""Build the private Grafana preflight and narrow fixture cleanup for both SSO checks."""

import re
import subprocess
from pathlib import Path

SSH = [
    "ssh",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ForwardAgent=no",
    "-o",
    "Hostname=109.173.40.247",
    "-o",
    "HostKeyAlias=[socrat.alchemmist.xyz]:2222",
    "socrat-0",
]

_ROUTE = (
    Path(__file__).with_name("controller_service.py").read_text()
    + """
os.environ['K3S_CONFIG_FILE']='/dev/null'
k=['kubectl','--kubeconfig','/etc/rancher/k3s/k3s.yaml','-n','cattle-monitoring-system']
origin, opener = grafana_transport(k)
"""
)
_HEALTH = """
req = urllib.request.Request(origin+'/api/health', headers={'Host': GRAFANA_HOST})
with opener.open(req, timeout=8) as response:
    if response.status != 200 or json.loads(response.read(8192)).get('database') != 'ok':
        raise RuntimeError('Grafana health not confirmed')
"""
_CLEANUP = """
import base64
cmd=k+['get','secret','socrat-grafana-admin','-o','json']
x=json.loads(subprocess.check_output(cmd, timeout=10))['data']
cred=base64.b64decode(x['admin-user'])+b':'+base64.b64decode(x['admin-password'])
auth='Basic '+base64.b64encode(cred).decode()
def api(method,path):
    req=urllib.request.Request(origin+path,method=method,headers={'Host':GRAFANA_HOST,'Authorization':auth})
    with opener.open(req,timeout=15) as response:
        return json.load(response)
users = api('GET','/api/users/search?query='+target)['users']
matching = [user for user in users if user['login'] == target]
if matching:
    if len(matching) != 1 or matching[0].get('name') not in names:
        raise RuntimeError('Unconfirmed Grafana fixture identity')
    uid = matching[0]['id']
    if type(uid) is not int or uid <= 0:
        raise RuntimeError('Invalid Grafana fixture ID')
    api('DELETE','/api/admin/users/'+str(uid))
    print('Temporary Grafana acceptance profile removed')
"""


def preflight() -> None:
    """Check only anonymous health before either test creates an identity."""
    subprocess.run(
        [*SSH, "python3", "-IB", "-"], input=(_ROUTE + _HEALTH).encode(), check=True, timeout=40
    )


def cleanup(username: str) -> None:
    """Recheck DNS before loading credentials; permit only generated test logins."""
    if not re.fullmatch(r"(identity|theme)-smoke-[0-9a-f]{10}", username):
        msg = "Not a temporary acceptance login"
        raise ValueError(msg)
    names = ["Temporary SSO acceptance probe"]
    if username.startswith("theme-"):
        names.append("Temporary theme acceptance probe")
    script = _ROUTE + f"target={username!r}\nnames={names!r}\n" + _CLEANUP
    subprocess.run([*SSH, "python3", "-IB", "-"], input=script.encode(), check=True, timeout=75)
