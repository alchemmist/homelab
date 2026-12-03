'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),cp=require('node:child_process'),path=require('node:path');
const chart=path.join(__dirname,'../../charts/n8n');const render=(...args)=>cp.execFileSync('helm',['template','n8n',chart,'--set','serviceVpn.enabled=false',...args],{encoding:'utf8'});
// The patched Node runtime belongs to the two n8n application containers: the main
// Deployment and the queue worker. The backup CronJob shares the image but runs
// backup.cjs, which needs no Google egress, so it stays unpatched on purpose.
// The previous assertion counted `name: NODE_OPTIONS` across the whole render, so it
// failed once a second workload legitimately set it. What matters is per container:
// exactly one entry, holding the expected preload. A container with no entry (preload
// silently dropped) and a container with two (conflicting NODE_OPTIONS, where Node keeps
// only one) must both fail, so each container is compared with a deep equal rather than
// a "contains" check, and the patched set is pinned so a future workload cannot opt out
// of the assertion by staying unnamed here.
const PATCHED_CONTAINERS=['n8n','worker'];
const preload=file=>`--require=/opt/n8n/yandex-extension/${file}-preload.js`;
// helm writes one `---` document per resource, so names cannot leak between workloads.
// Inside a document, container names and environment keys share the `- name: VALUE`
// shape, so the level of the first entry is the container level: entries at that level
// are the next container (initContainers and containers share it) and deeper entries are
// variables nested under the current container.
const nodeOptionsByContainer=rendered=>{
 const found={};
 for(const doc of rendered.split(/^---\s*$/m)){
  const lines=doc.split('\n');let container=null;let level=null;
  for(let i=0;i<lines.length;i+=1){
   const entry=/^( *)- name: (\S+)\s*$/.exec(lines[i]);
   if(!entry)continue;
   const indent=entry[1].length;
   if(level===null||indent<=level){level=indent;container=entry[2];if(PATCHED_CONTAINERS.includes(container))found[container]=[];continue;}
   if(entry[2]!=='NODE_OPTIONS'||!Object.hasOwn(found,container))continue;
   const value=/^ +value: '?([^']*)'?\s*$/.exec(lines[i+1]||'');
   found[container].push(value?value[1]:'<no inline value>');
  }
 }
 return found;};
const expected=file=>Object.fromEntries(PATCHED_CONTAINERS.map(name=>[name,[preload(file)]]));
test('disabled has no preload/module, enabled includes dependencies and one correct NODE_OPTIONS per patched container',()=>{
 const off=render('--set','googleTransportEnabled=false');assert.doesNotMatch(off,/google-transport|google-dns|NODE_OPTIONS/);
 const on=render('--set','googleTransportEnabled=true');for(const n of ['google-dns.js:','google-transport.js:','google-transport-preload.js:'])assert.ok(on.includes(n));assert.match(on,/--require=\/opt\/n8n\/yandex-extension\/google-transport-preload.js/);assert.deepEqual(nodeOptionsByContainer(on),expected('google-transport'));
 const both=render('--set','googleTransportEnabled=true','--set','googleDnsEnabled=true');assert.deepEqual(nodeOptionsByContainer(both),expected('google-transport'));
});
test('VPN-as-service uses own native subscription and official client, never SSH/infrastructure exit',()=>{
 const off=render('--set','serviceVpn.enabled=false');assert.doesNotMatch(off,/name: service-vpn|name: N8N_GOOGLE_SERVICE_VPN|secretName: n8n-service-vpn/);
 const on=render('--set','serviceVpn.enabled=true');for(const value of ['name: prepare-service-vpn','/app/bin/xray-linux-amd64','secretName: n8n-service-vpn','medium: Memory','readOnlyRootFilesystem: true'])assert.ok(on.includes(value),value);
 assert.doesNotMatch(on,/command: \[ssh\]|N8N_GOOGLE_SSH_EGRESS|venice-browser-egress|HostKeyAlias|hostNetwork: true/);
 assert.throws(()=>render('--set','serviceVpn.enabled=true','--set','googleTransportEnabled=false'));
});
