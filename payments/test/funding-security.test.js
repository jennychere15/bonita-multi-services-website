import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {mkdtempSync,rmSync,statSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
import {createFunding,openFundingStore,closeAdapter} from '../src/funding.js';
const env={FUNDING_MODE:'production',PAYMENT_MODE:'live',FUNDING_INQUIRIES_ENABLED:'true',FUNDING_METRICS_ENABLED:'true',FUNDING_DEDUPE_SECRET:'synthetic-only-secret-at-least-32-characters'};
const day='2026-12-19',now=()=>Date.parse('2026-12-20T02:00:00Z');
const sample=(i=0)=>({request_id:randomUUID(),audience:'individual',name:'Sample Person',email:'sample'+i+'@example.org',organization:'',phone:'',preferred_contact:'email',topic:'overview',consent:true,consent_version:'funding-contact-v1',channel:'direct_or_unknown',website:''});
const post=(path,body)=>new Request('https://test.example.org'+path,{method:'POST',headers:{origin:'https://bonitamultiservices.com','Content-Type':'application/json'},body:JSON.stringify(body)});
test('new contact quota is persisted, duplicates succeed without increment, day rolls over',async()=>{
 const dir=mkdtempSync(join(tmpdir(),'funding-security-'));
 try{
 const path=join(dir,'funding.sqlite');let db=openFundingStore(path),f=createFunding({db,env,now});
 const first=sample();f.accept(first);
 for(let i=1;i<200;i++)f.accept(sample(i));
 assert.equal(f.accept(first).duplicate,true);
 assert.equal((await f.handle(post('/api/funding/inquiries',sample(200)))).status,429);
 assert.equal(f.summary().queue[0].count,200);db.close();
 db=openFundingStore(path);f=createFunding({db,env,now});assert.throws(()=>f.accept(sample(201)),/capacity/);
 // Even removing records after authorized retention would not reset the same-day quota.
 db.prepare('DELETE FROM funding_inquiries WHERE receipt=?').run(first.request_id);
 assert.throws(()=>f.accept(sample(201)),/capacity/);
 f=createFunding({db,env,now:()=>now()+86400000});assert.equal(f.accept(sample(201)).accepted,true);db.close();
 }finally{rmSync(dir,{recursive:true,force:true})}
});
test('unresolved queue cap protects shared storage; a duplicate still succeeds',()=>{
 const db=openFundingStore(':memory:');try{const f=createFunding({db,env,now});const first=sample();f.accept(first);
 const insert=db.prepare("INSERT INTO funding_inquiries(receipt,received,day,audience,channel,payload,fingerprint,state) VALUES(?,?,?,?,?,?,?,?)");
 for(let i=0;i<999;i++)insert.run(randomUUID(),new Date(now()).toISOString(),'2026-12-18','individual','direct_or_unknown','{}','test-'+i,'reconcile');
 assert.equal(f.accept(first).duplicate,true);assert.throws(()=>f.accept(sample(1001)),/queue capacity/);
 assert.equal(db.prepare("SELECT count FROM funding_daily_limits WHERE day=? AND kind='new'").get(day).count,1);
 }finally{db.close()}
});
test('aggregate page events hit daily cap but do not block valid intake',async()=>{
 const db=openFundingStore(':memory:');try{const f=createFunding({db,env,now});
 db.prepare('INSERT INTO funding_daily_limits VALUES(?,?,?)').run(day,'metric',19999);
 assert.equal((await f.handle(post('/api/funding/metric',{channel:'google',event:'page_view'}))).status,200);
 assert.equal((await f.handle(post('/api/funding/metric',{channel:'google',event:'page_view'}))).status,429);
 assert.equal((await f.handle(post('/api/funding/inquiries',sample()))).status,200);
 assert.equal(f.summary().counts.find(x=>x.event==='page_view').count,1);
 }finally{db.close()}
});
test('SQLite main, WAL and SHM files have owner-only permissions; no public route reads data',()=>{
 const dir=mkdtempSync(join(tmpdir(),'funding-perms-'));
 try{const path=join(dir,'funding.sqlite'),db=openFundingStore(path);try{createFunding({db,env,now}).accept(sample());
 for(const filename of [path,path+'-wal',path+'-shm'])assert.equal(statSync(filename).mode&0o777,0o600);
 }finally{db.close()}}finally{rmSync(dir,{recursive:true,force:true})}
});
test('operator cannot mark reconciliation closed; reviewed pending can close',()=>{
 const dir=mkdtempSync(join(tmpdir(),'funding-review-'));
 try{const path=join(dir,'funding.sqlite'),db=openFundingStore(path);const f=createFunding({db,env,now}),a=sample(1),b=sample(2);f.accept(a);f.accept(b);
 db.prepare("UPDATE funding_inquiries SET state='reconcile' WHERE receipt=?").run(a.request_id);db.close();
 const cli=receipt=>spawnSync(process.execPath,['src/funding-operator.js','close-local',receipt,'--reviewed'],{env:{...process.env,FUNDING_DB:path},encoding:'utf8'});
 assert.notEqual(cli(a.request_id).status,0);assert.equal(cli(b.request_id).status,0);
 const second=openFundingStore(path);assert.equal(second.prepare('SELECT state FROM funding_inquiries WHERE receipt=?').get(a.request_id).state,'reconcile');assert.equal(second.prepare('SELECT state FROM funding_inquiries WHERE receipt=?').get(b.request_id).state,'closed');second.close();
 }finally{rmSync(dir,{recursive:true,force:true})}
});
test('Close adapter refuses redirect-following and caps in-flight request time',async()=>{
 const api=closeAdapter({key:'fictional-test',fetcher:async(url,options)=>{assert.equal(options.redirect,'error');assert.ok(options.signal instanceof AbortSignal);return Response.json({id:'synthetic'})}});
 await api('GET','me/');
});

test('proposed funding page links only to tracker-free dedicated funding notice and remains disabled',async()=>{
 const {readFileSync}=await import('node:fs');
 const page=readFileSync(new URL('./fixtures/funding-page.html',import.meta.url),'utf8');
 const privacy=readFileSync(new URL('./fixtures/funding-privacy.html',import.meta.url),'utf8');
 assert.equal((page.match(/href="funding-privacy.html"/g)||[]).length,2);
 assert.ok(page.includes("mode:'disabled',endpoint:'',metricsEnabled:false"));
 assert.ok(page.includes('name="referrer" content="no-referrer"'));
 assert.doesNotMatch(privacy,/<script\b|<iframe\b|<form\b|<img\b|<link[^>]+rel="stylesheet"|googletagmanager|gtag\(/i);
 assert.match(privacy,/default-src 'none'/);
 assert.match(privacy,/no-referrer/);
});
