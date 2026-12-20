// Isolated funding intake. No dependencies on the payment database, Stripe, mail or existing intake outbox.
import { DatabaseSync } from 'node:sqlite';
import { createHmac, timingSafeEqual } from 'node:crypto';
import { mkdirSync, chmodSync } from 'node:fs';
import { dirname } from 'node:path';
const TOPICS={individual:['overview','callback'],clinic:['overview','meeting'],attorney:['overview','meeting'],provider:['partnership','meeting']};
const CHANNELS=['google','bing','linkedin','facebook','instagram','nextdoor','email','qr','partner','other','direct_or_unknown'];
const KEYS='request_id audience name email organization phone preferred_contact topic consent consent_version channel website'.split(' ').sort().join('|');
const eastDay=t=>new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).format(t);
class Invalid extends Error{}
class Capacity extends Error{}
// Proposed caps: aggregate only (no IP addresses, device IDs, or external trackers).
const DAILY_NEW_LIMIT=200, PENDING_LIMIT=1000, DAILY_METRIC_LIMIT=20000;
const integerCount=(db,sql,...params)=>Number(db.prepare(sql).get(...params).n);
const check=(x)=>{if(!x)throw new Invalid('invalid inquiry')};
function inputString(p,k,max,required=true){check(typeof p[k]==='string'&&p[k].length<=max&&!/[\x00-\x1f\x7f]/.test(p[k]));const v=p[k].trim();check(!required||v.length);return v}
export function validate(p){
 check(p&&typeof p==='object'&&!Array.isArray(p)&&Object.keys(p).sort().join('|')===KEYS);
 const request_id=inputString(p,'request_id',36), audience=inputString(p,'audience',20),topic=inputString(p,'topic',20),channel=inputString(p,'channel',25);
 check(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(request_id)&&Object.hasOwn(TOPICS,audience)&&TOPICS[audience].includes(topic)&&CHANNELS.includes(channel));
 const name=inputString(p,'name',80),organization=inputString(p,'organization',100,false),email=inputString(p,'email',160).toLowerCase();
 check(/^[\p{L}\p{M} .’'-]+$/u.test(name)&&/^[^\s@<>]+@[^\s@<>]+\.[a-z]{2,}$/i.test(email));
 check(audience==='individual'?!organization:!!organization&&/[\p{L}]/u.test(organization)&&/^[\p{L}\p{M}\p{N} .,'&()’\-]+$/u.test(organization)&&!/\d{5,}/.test(organization));
 let phone=inputString(p,'phone',24,false);let digits=phone.replace(/\D/g,'');
 if(phone){check(/^[+\d ().-]+$/.test(phone)&&digits.length>=10&&digits.length<=15);phone=phone.startsWith('+')?'+'+digits:digits.length===10?'+1'+digits:'+'+digits}
 const preferred_contact=inputString(p,'preferred_contact',10);check(['email','phone'].includes(preferred_contact)&&(preferred_contact!=='phone'||phone));
 check(p.consent===true&&p.consent_version==='funding-contact-v1'&&p.website==='');
 return {request_id,audience,name,email,organization,phone,preferred_contact,topic,consent:true,consent_version:'funding-contact-v1',channel};
}
export function openFundingStore(path,{recover=false}={}){
 if(path!==':memory:')mkdirSync(dirname(path),{recursive:true,mode:0o700});
 const db=new DatabaseSync(path);
 if(path!==':memory:')chmodSync(path,0o600);
 db.exec(`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;
 CREATE TABLE IF NOT EXISTS funding_inquiries (receipt TEXT PRIMARY KEY,received TEXT NOT NULL,day TEXT NOT NULL,audience TEXT NOT NULL,channel TEXT NOT NULL,payload TEXT NOT NULL,fingerprint TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',lead_id TEXT,task_id TEXT,opportunity_id TEXT,step TEXT,resolved TEXT);
 CREATE UNIQUE INDEX IF NOT EXISTS funding_daily_identity ON funding_inquiries(day,fingerprint);
 CREATE TABLE IF NOT EXISTS funding_metrics(day TEXT NOT NULL,channel TEXT NOT NULL,event TEXT NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(day,channel,event));
 CREATE TABLE IF NOT EXISTS funding_daily_limits(day TEXT NOT NULL,kind TEXT NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(day,kind));
 CREATE INDEX IF NOT EXISTS funding_queue_state ON funding_inquiries(state);`);
 // A crash during routing means the remote outcome may be uncertain.
 if(recover)db.prepare("UPDATE funding_inquiries SET state='reconcile',step='interrupted write' WHERE state='routing'").run();
 return db;
}
function transaction(db,fn){db.exec('BEGIN IMMEDIATE');try{const result=fn();db.exec('COMMIT');return result}catch(e){db.exec('ROLLBACK');throw e}}
// Persistent caps survive a restart and local receipt deletion.
function useDailyQuota(db,day,kind,limit){
 const count=integerCount(db,'SELECT COALESCE(SUM(count),0) AS n FROM funding_daily_limits WHERE day=? AND kind=?',day,kind);
 if(count>=limit)throw new Capacity('daily capacity');
 db.prepare('INSERT INTO funding_daily_limits VALUES(?,?,1) ON CONFLICT(day,kind) DO UPDATE SET count=count+1').run(day,kind);
}
const bump=(db,day,channel,event)=>db.prepare('INSERT INTO funding_metrics VALUES(?,?,?,1) ON CONFLICT(day,channel,event) DO UPDATE SET count=count+1').run(day,channel,event);
export function createFunding({env={},db=null,now=Date.now}={}){
 const mode=env.FUNDING_MODE||'disabled', staging=mode==='staging';
 const enabled=env.FUNDING_INQUIRIES_ENABLED==='true'&&((mode==='production'&&env.PAYMENT_MODE==='live')||(staging&&env.PAYMENT_MODE==='sandbox')),metrics=env.FUNDING_METRICS_ENABLED==='true';
 const stageToken=env.FUNDING_STAGE_TOKEN||'';
 if(enabled&&staging&&stageToken.length<32)throw Error('Funding staging token required');
 const secret=env.FUNDING_DEDUPE_SECRET||'',origins=(env.FUNDING_ALLOWED_ORIGINS||'https://bonitamultiservices.com').split(',').map(s=>s.trim()).filter(Boolean);
 if(enabled&&secret.length<32)throw Error('Funding dedupe secret required');
 if(enabled&&!db)db=openFundingStore(env.FUNDING_DB||'/var/data/funding.sqlite',{recover:true});
 const guards=new Map();
 function accept(p){
    if(!enabled||!db)throw Error('funding paused');
    p=validate(p);const time=now(),day=eastDay(time),payload=JSON.stringify(p),fp=createHmac('sha256',secret).update(p.audience+'|'+p.email).digest('hex');
    return transaction(db,()=>{
      const before=db.prepare('SELECT payload FROM funding_inquiries WHERE receipt=?').get(p.request_id);
      if(before){check(before.payload===payload);return {accepted:true,duplicate:true,receipt:p.request_id}}
      const old=db.prepare('SELECT payload FROM funding_inquiries WHERE day=? AND fingerprint=?').get(day,fp);
      if(old){const original=JSON.parse(old.payload);check(['name','organization','phone','preferred_contact','topic'].every(k=>original[k]===p[k]));return {accepted:true,duplicate:true}}
      if(integerCount(db,"SELECT count(*) AS n FROM funding_inquiries WHERE state IN ('pending','routing','reconcile')")>=PENDING_LIMIT)throw new Capacity('review queue capacity');
      useDailyQuota(db,day,'new',DAILY_NEW_LIMIT);
      db.prepare('INSERT INTO funding_inquiries(receipt,received,day,audience,channel,payload,fingerprint) VALUES(?,?,?,?,?,?,?)').run(p.request_id,new Date(time).toISOString(),day,p.audience,p.channel,payload,fp);
      if(metrics)bump(db,day,p.channel,'accepted_'+p.audience);
      return {accepted:true,receipt:p.request_id,duplicate:false};
    })
 }
 function recordMetric(p){if(!enabled||!metrics||!db)throw Error('metrics paused');check(p&&Object.keys(p).sort().join('|')==='channel|event'&&['page_view','inquiry_open'].includes(p.event)&&CHANNELS.includes(p.channel));const day=eastDay(now());return transaction(db,()=>{useDailyQuota(db,day,'metric',DAILY_METRIC_LIMIT);bump(db,day,p.channel,p.event);return{ok:true}})}
 const rate=(k,limit)=>{const minute=Math.floor(now()/60000),prior=guards.get(k);const count=prior?.minute===minute?prior.count+1:1;guards.set(k,{minute,count});return count<=limit}
 function response(status,value,origin){return new Response(status===204?null:JSON.stringify(value),{status,headers:{'Content-Type':'application/json','Cache-Control':'no-store','X-Content-Type-Options':'nosniff',...(origin?{'Access-Control-Allow-Origin':origin,'Vary':'Origin','Access-Control-Allow-Methods':'POST, OPTIONS','Access-Control-Allow-Headers':staging?'Content-Type, X-BMS-Funding-Test':'Content-Type'}:{})}})}
 async function handle(request){
  const path=new URL(request.url).pathname;
  if(!['/api/funding/inquiries','/api/funding/metric'].includes(path))return null;
  const origin=request.headers.get('origin');if(!origins.includes(origin))return response(403,{error:'origin not allowed'});
  if(request.method==='OPTIONS')return response(204,null,origin);
  if(request.method!=='POST')return response(405,{error:'method not allowed'},origin);
  if(staging&&enabled){const presented=Buffer.from(request.headers.get('x-bms-funding-test')||'');const expected=Buffer.from(stageToken);if(presented.length!==expected.length||!timingSafeEqual(presented,expected))return response(403,{error:'staging authorization required'},origin);}
  if(!enabled||(path.endsWith('/metric')&&!metrics))return response(503,{error:'paused'},origin);
  if(!rate(path,path.endsWith('/metric')?240:40))return response(429,{error:'try later'},origin);
  try{
   check(request.headers.get('content-type')?.split(';')[0]==='application/json');
   const raw=await request.text();check(Buffer.byteLength(raw)>0&&Buffer.byteLength(raw)<=4096);
   const payload=JSON.parse(raw);if(staging&&path.endsWith('/inquiries'))check(typeof payload.email==='string'&&/@example\.org$/i.test(payload.email)&&/^Sample /i.test(payload.name));return response(200,path.endsWith('/metric')?recordMetric(payload):accept(payload),origin);
  }catch(e){return e instanceof Capacity?response(429,{error:'inquiry capacity reached; please contact the office'},origin):e instanceof Invalid||e instanceof SyntaxError?response(400,{error:'invalid contact request; please call the office if needed'},origin):response(503,{error:'receipt not confirmed'},origin)}
 }
 return {handle,accept,recordMetric,db,summary:()=>({counts:db?.prepare('SELECT day,channel,event,count FROM funding_metrics ORDER BY day,channel,event').all()||[],queue:db?.prepare('SELECT audience,state,count(*) AS count FROM funding_inquiries GROUP BY audience,state').all()||[]})};
}
const validId=(id,prefix)=>typeof id==='string'&&new RegExp('^'+prefix+'_[A-Za-z0-9]+$').test(id);
const nextReview=timestamp=>{for(let t=timestamp+2*3600000;t<timestamp+8*86400000;t+=15*60000){const x=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',weekday:'short',hour:'2-digit',hourCycle:'h23'}).formatToParts(t).map(p=>[p.type,p.value]));if(!['Sat','Sun'].includes(x.weekday)&&+x.hour>=10&&+x.hour<16)return new Date(t).toISOString()}throw Error('review window')};
export function closeAdapter({key,fetcher=fetch}){
 return async(method,path,body)=>{if(!key)throw Error('Close credential missing');let r;try{r=await fetcher('https://api.close.com/api/v1/'+path,{method,headers:{Authorization:'Basic '+Buffer.from(key+':').toString('base64'),'Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{}),redirect:'error',signal:AbortSignal.timeout(15000)});}catch{throw Error('Close request uncertain')}
 if(!r.ok)throw Error('Close HTTP '+r.status);return await r.json()};
}
// Manual reviewed routing only. Never call this from public form routes.
export async function routeReviewed({db,config,api,receipt,reviewed,existingLeadId,newReviewed,opportunity=false,now=Date.now}){
 if(!reviewed||Boolean(existingLeadId)===Boolean(newReviewed))throw Error('explicit identity and suppression review required');
 const row=db.prepare('SELECT * FROM funding_inquiries WHERE receipt=?').get(receipt);
 if(!row||row.state!=='pending')throw Error('not pending; reconcile manually');
 const p=JSON.parse(row.payload),cfg=config.routes[p.audience];
 if(!cfg||!validId(config.owner,'user')||!validId(config.lead_status,'stat')||(opportunity&&(p.audience==='individual'||!validId(cfg.start_status,'stat'))))throw Error('invalid routing configuration');
 if(existingLeadId&&!validId(existingLeadId,'lead'))throw Error('invalid lead');
 if(db.prepare("UPDATE funding_inquiries SET state='routing',step='reviewed' WHERE receipt=? AND state='pending'").run(receipt).changes!==1)throw Error('claimed');
 let lid=existingLeadId;const step=(s)=>db.prepare('UPDATE funding_inquiries SET step=? WHERE receipt=?').run(s,receipt);
 try{
  if(lid){const lead=await api('GET','lead/'+lid+'/?_fields=id,status_id,contacts,opportunities');const matches=(lead.contacts||[]).flatMap(c=>c.emails||[]).filter(e=>e.email?.toLowerCase()===p.email);
    if(lead.id!==lid||config.suppressed_lead_status_ids.includes(lead.status_id)||!matches.length||matches.some(e=>e.is_unsubscribed!==false))throw Error('identity or suppression unverified');
    if(opportunity&&(lead.opportunities||[]).some(o=>o.pipeline_id===cfg.pipeline||o.status_id===cfg.start_status))throw Error('duplicate opportunity');
  }else{
    step('creating lead');const kind=p.audience==='individual'?'direct':'office';const lead=await api('POST','lead/',{name:p.organization||p.name,status_id:config.lead_status,description:'BMS funding contact-only inquiry. Receipt '+receipt+'. No application or provider handoff.',contacts:[{name:p.name,emails:[{email:p.email,type:kind}],...(p.phone?{phones:[{phone:p.phone,type:kind}]}:{})}]});lid=lead.id;
  }
  if(!validId(lid,'lead'))throw Error('uncertain lead');
  db.prepare('UPDATE funding_inquiries SET lead_id=?,step=? WHERE receipt=?').run(lid,'creating task',receipt);
  const cadence=p.audience==='individual'?'One optional business-day 2 review; close if no reply.':'Review business days 2, 5, and 10 after first contact only if eligible.';
  const task=await api('POST','task/',{_type:'lead',lead_id:lid,assigned_to:config.owner,date:nextReview(now()),disable_notification:true,is_complete:false,text:'BMS funding inbound review. Receipt: '+receipt+' | audience='+p.audience+' | topic='+p.topic+' | source='+p.channel+' | method='+p.preferred_contact+' | consent='+p.consent_version+' | received='+row.received+'. Verify requested contact, suppression and permissions. No application, referral authorization or automatic outreach. '+cadence});
  if(!validId(task.id,'task'))throw Error('uncertain task');
  db.prepare('UPDATE funding_inquiries SET task_id=?,step=? WHERE receipt=?').run(task.id,'task created',receipt);
  if(opportunity){step('creating B2B opportunity');const opp=await api('POST','opportunity/',{lead_id:lid,status_id:cfg.start_status,user_id:config.owner,value:0,confidence:0,note_html:'<body><p>Reviewed inbound B2B inquiry '+receipt+'. Research stage only.</p></body>'});if(!validId(opp.id,'oppo'))throw Error('uncertain opportunity');db.prepare('UPDATE funding_inquiries SET opportunity_id=? WHERE receipt=?').run(opp.id,receipt)}
  db.prepare("UPDATE funding_inquiries SET state='routed',step='complete',resolved=? WHERE receipt=?").run(new Date(now()).toISOString(),receipt);
 }catch{db.prepare("UPDATE funding_inquiries SET state='reconcile' WHERE receipt=?").run(receipt);throw Error('Routing stopped; reconcile existing receipt and saved IDs before retry')}
}
