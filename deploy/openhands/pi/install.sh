#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
work=$(mktemp -d)
trap 'rm -rf "${work}"' EXIT
k=(kubectl --context Socrat -n openhands)
run=("${k[@]}" exec -i openhands-0 -c agent-canvas --)
root=/home/openhands/.openhands/pi-1.10.0
curl -fsSL --max-time 120 https://github.com/rtk-ai/rtk/releases/download/v1.4.0/rtk-x86_64-unknown-linux-musl.tar.gz -o "${work}/rtk.tgz"
echo "de84bd34266d0bcf78b7a33c94e603611ad29df3eacf8cc24cec411466d141c9  ${work}/rtk.tgz" | shasum -a 256 -c -
"${run[@]}" sh -ec "umask 077; mkdir -p \"\${1}/home\"; chmod 700 \"\${1}\"" sh "${root}"
cp package.json package-lock.json "${work}/"
patcher="${PWD}/../../mcp/clients/patch_npm.py"
(cd "${work}" && python3 "${patcher}" pi)
COPYFILE_DISABLE=1 tar cf - pi-acp agent/settings.json agent/models.json agent/extensions/rtk.ts -C "${work}" package.json package-lock.json pi-acp-0.0.36-homelab.tar pi-coding-agent-1.10.0-homelab.tar protobufjs-7.6.6-homelab.tar | "${run[@]}" tar xf - -C "${root}"
"${run[@]}" tar xzf - -C "${root}" rtk <"${work}/rtk.tgz"
"${run[@]}" sh -ec "cd \"\${1}\"; npm ci --ignore-scripts --no-audit --no-fund; ./rtk --version; node_modules/.bin/pi --version" sh "${root}"
"${run[@]}" timeout 45 python - <smoke.py
"${k[@]}" get secret openhands-model -o jsonpath='{.data.api-key}' | "${run[@]}" python -c '
import base64,json,os,pathlib,sys,tempfile,urllib.request
key=base64.b64decode(sys.stdin.read(), validate=True).decode().strip()
agent=pathlib.Path(sys.argv[1])/"agent"
provider=json.loads((agent/"models.json").read_text())["providers"]["socrat"]
request=urllib.request.Request(provider["baseUrl"]+"/models",headers={"Authorization":"Bearer "+key})
with urllib.request.urlopen(request,timeout=10) as response:
    assert {provider["models"][0]["id"]} == {m["id"] for m in json.load(response)["data"]}
with tempfile.NamedTemporaryFile(dir=agent,mode="w",delete=False) as f:
    json.dump({"socrat":{"type":"api_key","key":key}},f)
os.replace(f.name,agent/"auth.json")
' "${root}"
"${run[@]}" timeout 45 python - <check.py
"${run[@]}" python - <profile.py
