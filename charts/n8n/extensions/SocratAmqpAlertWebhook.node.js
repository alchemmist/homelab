'use strict';
const {createHash,timingSafeEqual}=require('node:crypto');
const {sanitize}=require('./SocratAlertWebhook.node');
const {logEvent}=require('./event-log');
const digest=value=>createHash('sha256').update(value).digest();
const fields=['status','fingerprint','labels','annotations','startsAt','endsAt','generatorURL','name','summary'];

class SocratAmqpAlertWebhook {
 constructor(){
  this.description={
   displayName:'Socrat AMQP Alert Webhook',name:'socratAmqpAlertWebhook',group:['trigger'],version:1,
   description:'Authenticate and persist alerts to SPI and the dedicated bot publisher before acknowledging',
   defaults:{name:'Alertmanager Webhook'},inputs:[],outputs:['main'],
   credentials:[{name:'socratAlertIngress',required:true},{name:'httpHeaderAuth',required:true},{name:'socratBotPublisher',required:true}],
   webhooks:[{name:'default',httpMethod:'POST',isFullPath:true,path:'={{$parameter["path"]}}',responseMode:'onReceived',responseCode:200}],
   properties:[{displayName:'Publish Bot Alerts',name:'publishBotAlerts',type:'boolean',default:false},{displayName:'Path',name:'path',type:'string',default:'socrat-alerts'}]
  };
 }
 async webhook(context){
  context=context||this;
  const req=context.getRequestObject(),res=context.getResponseObject();
  const fail=(status,message)=>{res.writeHead(status);res.end(message);return {noWebhookResponse:true};};
  const ingress=await context.getCredentials('socratAlertIngress');
  const auth=req.headers.authorization;
  if(!ingress.token||typeof auth!=='string'||!timingSafeEqual(digest(auth),digest('Bearer '+ingress.token)))return fail(401,'Unauthorized');
  const worker=await context.getCredentials('httpHeaderAuth');
  const publish=context.getNodeParameter('publishBotAlerts',false)===true;
  const publisher=publish?await context.getCredentials('socratBotPublisher'):null;
  if((publish&&!publisher.token)||worker.name!=='X-Worker-Token'||!worker.value)return fail(503,'Missing credentials');
  const body=req.body;
  if(!Array.isArray(body?.alerts)||!body.alerts.length||body.alerts.length>200||
     body.alerts.some(a=>!a||typeof a!=='object'||Array.isArray(a))||Buffer.byteLength(JSON.stringify(body))>512000)return fail(400,'Invalid alert group');
  const alerts=body.alerts.map(a=>Object.fromEntries(fields.filter(k=>Object.hasOwn(a,k)).map(k=>[k,a[k]])));
  const projected=sanitize({externalURL:String(body.externalURL||'socrat-alerts'),alerts},[ingress.token,worker.value,...(publish?[publisher.token]:[])]);
  const raw=JSON.stringify(projected);
  if(Buffer.byteLength(raw)>512000)return fail(400,'Invalid alert group');
  async function send(url,headers,expected){
   const response=await fetch(url,{method:'POST',redirect:'error',headers:{'Content-Type':'application/json',...headers},body:raw,signal:AbortSignal.timeout(8000)});
   if(!response.ok||(await response.json()).accepted!==expected)throw new Error('Queue unavailable');
  }
  const [spi,bot]=await Promise.allSettled([
   send('http://spi-triage.automation.svc:8080/enqueue-group',{'X-Worker-Token':worker.value},alerts.length),
   publish?send('http://bot-alerts.automation.svc:8080/group',{'X-Publisher-Token':publisher.token},true):Promise.resolve()
  ]);
  if(spi.status==='rejected')logEvent('spi-triage','handoff_failed');
  if(bot.status==='rejected')logEvent('bot-alerts','handoff_failed');
  if(spi.status==='rejected'||bot.status==='rejected')return fail(503,'Retry delivery');
  return {workflowData:[[{json:{accepted:alerts.length}}]],webhookResponse:{status:'accepted'}};
 }
}
module.exports={SocratAmqpAlertWebhook};
