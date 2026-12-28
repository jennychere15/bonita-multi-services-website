"""Sandbox-only BMS/QNP operations portal. No live external integrations."""
import os, json, sqlite3, secrets, hashlib, hmac, re, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import date
from urllib.parse import urlparse

BASE=Path(__file__).parent
DB=os.environ.get('OPS_DB',str(BASE/'sandbox.sqlite3'))
ADMIN=os.environ.get('OPS_ADMIN_TOKEN','')
STATES=set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
SERVICES={
 'QNP':['Mobile notary','Remote online notary','Loan signing','Apostille coordination','Document courier','Translation','Document administration','Print services','Wedding officiant'],
 'BMS':['Tax preparation','Bookkeeping','Business consulting','Administrative support','Cleaning','Moving','Translation','Event services','Wedding officiant','Photography','Marketing','Web services','Corporate lodging','Office rental']}
class Problem(Exception): pass
def require(ok,msg):
 if not ok: raise Problem(msg)
def clean(d,k,n=160):
 v=d.get(k,''); require(isinstance(v,str) and 0<len(v.strip())<=n,f'Invalid {k}'); return v.strip()
def enum(d,k,choices):
 v=clean(d,k); require(v in choices,f'Invalid {k}'); return v
def cents(d,k):
 v=d.get(k); require(type(v) is int and 0<=v<=100000000,f'Invalid {k}'); return v
def tokenhash(s): return hashlib.sha256(s.encode()).hexdigest()
def uid(prefix): return prefix+'-'+secrets.token_hex(8)
def db():
 c=sqlite3.connect(DB,timeout=10);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');return c
def init():
 with db() as c:
  c.executescript("""
 CREATE TABLE IF NOT EXISTS providers(id TEXT PRIMARY KEY,brand TEXT,company TEXT,email TEXT,service TEXT,state TEXT,zip TEXT,status TEXT DEFAULT 'applied',expiry TEXT,rate INTEGER,approved_ref TEXT,token_hash TEXT,UNIQUE(brand,email,service,state,zip));
 CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,brand TEXT,service TEXT,state TEXT,zip TEXT,contact TEXT,email TEXT,requested TEXT,scope TEXT,status TEXT DEFAULT 'request',provider_id TEXT REFERENCES providers(id),quote INTEGER,cost INTEGER,fees INTEGER,payment_ref TEXT,payment INTEGER,qa_ref TEXT,payout_ref TEXT,approval_ref TEXT);
 CREATE UNIQUE INDEX IF NOT EXISTS payment_unique ON jobs(brand,payment_ref) WHERE payment_ref IS NOT NULL;
 CREATE UNIQUE INDEX IF NOT EXISTS payout_unique ON jobs(brand,payout_ref) WHERE payout_ref IS NOT NULL;
 CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,at TEXT DEFAULT CURRENT_TIMESTAMP,entity TEXT,action TEXT,actor TEXT);
 """)
def audit(c,e,a,actor): c.execute('INSERT INTO audit(entity,action,actor) VALUES(?,?,?)',(e,a,actor))
def read(c,table,id):
 row=c.execute(f'SELECT * FROM {table} WHERE id=?',(id,)).fetchone();require(row is not None,'Not found');return dict(row)
def public_provider(p):
 return {k:v for k,v in p.items() if k!='token_hash'}
def valid_email(d):
 v=clean(d,'email').lower();require(re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',v),'Invalid email');return v
def coverage(d):
 brand=enum(d,'brand',SERVICES); service=enum(d,'service',SERVICES[brand]);state=enum(d,'state',STATES);z=clean(d,'zip',5);require(re.fullmatch(r'\d{5}',z),'ZIP must be five digits')
 require(service!='Office rental' or (state=='FL' and z=='34135'),'Office rental is local only')
 return brand,service,state,z
def route(c,path,d,actor):
 if path=='/api/apply':
  b,s,st,z=coverage(d);require(d.get('consent') is True,'Consent required');email=valid_email(d);company=clean(d,'company')
  old=c.execute('SELECT id FROM providers WHERE brand=? AND email=? AND service=? AND state=? AND zip=?',(b,email,s,st,z)).fetchone()
  if old:return {'message':'Application already on file; no duplicate created.'}
  id=uid('PR');c.execute('INSERT INTO providers(id,brand,company,email,service,state,zip) VALUES(?,?,?,?,?,?,?)',(id,b,company,email,s,st,z));audit(c,id,'applied','public');return {'id':id,'message':'Application received; approval is not guaranteed.'}
 if path=='/api/request':
  b,s,st,z=coverage(d);require(d.get('consent') is True,'Consent required')
  contact=clean(d,'contact');email=valid_email(d);requested=clean(d,'requested',80);scope=clean(d,'scope',300)
  old=c.execute("SELECT id FROM jobs WHERE brand=? AND email=? AND service=? AND state=? AND zip=? AND requested=? AND scope=? AND status NOT IN ('cancelled','reconciled')",(b,email,s,st,z,requested,scope)).fetchone()
  if old:return {'message':'Matching open request already exists.'}
  id=uid(b);c.execute('INSERT INTO jobs(id,brand,service,state,zip,contact,email,requested,scope) VALUES(?,?,?,?,?,?,?,?,?)',(id,b,s,st,z,contact,email,requested,scope));audit(c,id,'request','public');return {'id':id,'message':'Request received; no appointment or fee is confirmed.'}
 if path=='/api/provider/respond':
  require(actor.startswith('PR-'),'Provider access required');j=read(c,'jobs',clean(d,'id'));require(j['provider_id']==actor and j['status']=='offered','Offer not available')
  p=read(c,'providers',actor);require(p['status']=='active' and p['expiry']>=date.today().isoformat(),'Provider not eligible')
  action=enum(d,'action',['accept','decline']);status='assigned' if action=='accept' else 'paid'
  c.execute('UPDATE jobs SET status=?,provider_id=? WHERE id=?',(status,actor if action=='accept' else None,j['id']));audit(c,j['id'],action,actor);return {'status':status}
 require(actor=='staff','Staff access required')
 if path=='/api/provider/approve':
  p=read(c,'providers',clean(d,'id'));require(p['status']=='applied','Already reviewed');require(all(d.get(x) is True for x in ('credentials','agreement','insurance','payout_ready','owner_approved')),'All review gates required')
  expiry=clean(d,'expiry',10);require(date.fromisoformat(expiry)>=date.today(),'Credential expiry must be current')
  ref=clean(d,'reference');rate=cents(d,'rate');t=secrets.token_urlsafe(32)
  c.execute("UPDATE providers SET status='active',expiry=?,rate=?,approved_ref=?,token_hash=? WHERE id=?",(expiry,rate,ref,tokenhash(t),p['id']));audit(c,p['id'],'approved','staff');return {'id':p['id'],'provider_token':t,'message':'Sandbox credential; give only to approved provider via secure channel.'}
 if path=='/api/provider/suspend':
  p=read(c,'providers',clean(d,'id'));require(p['status']=='active','Not active');c.execute("UPDATE providers SET status='suspended',token_hash=NULL WHERE id=?",(p['id'],));audit(c,p['id'],'suspended','staff');return {'status':'suspended'}
 if path=='/api/job':
  j=read(c,'jobs',clean(d,'id'));action=enum(d,'action',['quote','verify_payment','offer','start','complete','approve_payout','record_payout','cancel'])
  st=j['status'];id=j['id']
  if action=='quote':
   require(st=='request','Quote only a new request');q,co,f=[cents(d,k) for k in ('quote','cost','fees')];require(q>0 and q>=co+f,'Quote must cover direct costs');require(d.get('customer_agreed') is True and d.get('lawful_scope') is True,'Scope and customer acceptance required')
   c.execute("UPDATE jobs SET quote=?,cost=?,fees=?,status='quoted' WHERE id=?",(q,co,f,id))
  elif action=='verify_payment':
   require(st=='quoted','Quote first');ref=clean(d,'reference');require(d.get('brand')==j['brand'],'Merchant brand mismatch');p=cents(d,'amount');require(p==j['quote'],'Amount differs from quote')
   require(d.get('settled') is True,'Verify settlement before recording');c.execute("UPDATE jobs SET payment_ref=?,payment=?,status='paid' WHERE id=?",(ref,p,id))
  elif action=='offer':
   require(st=='paid','Payment must be verified');p=read(c,'providers',clean(d,'provider_id'));require(p['status']=='active' and p['expiry']>=date.today().isoformat(),'Provider not eligible')
   require(all(p[k]==j[k] for k in ('brand','service','state','zip')),'Provider coverage mismatch');require(j['cost']==p['rate'],'Agreed provider rate mismatch')
   c.execute("UPDATE jobs SET provider_id=?,status='offered' WHERE id=?",(p['id'],id))
  elif action=='start':
   require(st=='assigned','Provider must accept first');p=read(c,'providers',j['provider_id']);require(p['status']=='active' and p['expiry']>=date.today().isoformat(),'Provider no longer eligible');c.execute("UPDATE jobs SET status='in_progress' WHERE id=?",(id,))
  elif action=='complete':
   require(st=='in_progress','Job must start first');require(d.get('verified') is True,'Completion evidence required');c.execute("UPDATE jobs SET qa_ref=?,status='qa_complete' WHERE id=?",(clean(d,'reference'),id))
  elif action=='approve_payout':
   require(st=='qa_complete','Verified completion required');require(d.get('owner_approved') is True and d.get('no_dispute') is True,'Owner approval and dispute check required');c.execute("UPDATE jobs SET approval_ref=?,status='payout_approved' WHERE id=?",(clean(d,'reference'),id))
  elif action=='record_payout':
   require(st=='payout_approved','Owner must approve first');require(d.get('brand')==j['brand'] and cents(d,'amount')==j['cost'] and d.get('actual_remittance') is True,'Actual remittance, brand and amount must match');c.execute("UPDATE jobs SET payout_ref=?,status='reconciled' WHERE id=?",(clean(d,'reference'),id))
  elif action=='cancel':
   require(st in ('request','quoted'),'Paid jobs require separate refund/dispute handling; escalate');c.execute("UPDATE jobs SET status='cancelled' WHERE id=?",(id,))
  audit(c,id,action,'staff');return {'status':read(c,'jobs',id)['status']}
 raise Problem('Unknown action')

class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def actor(self,c):
  auth=self.headers.get('Authorization','')
  if not auth.startswith('Bearer '):return 'public'
  t=auth[7:]
  if ADMIN and hmac.compare_digest(t,ADMIN):return 'staff'
  p=c.execute("SELECT id FROM providers WHERE token_hash=? AND status='active'",(tokenhash(t),)).fetchone()
  return p['id'] if p else 'public'
 def send(self,status,body,ctype='application/json'):
  if isinstance(body,dict):body=json.dumps(body)
  body=body.encode();self.send_response(status);self.send_header('Content-Type',ctype+'; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");self.end_headers();self.wfile.write(body)
 def do_GET(self):
  path=urlparse(self.path).path
  if path in ('/','/app.js','/style.css'):
   f={'/':'index.html','/app.js':'app.js','/style.css':'style.css'}[path];return self.send(200,(BASE/f).read_text(),{'/':'text/html','/app.js':'text/javascript','/style.css':'text/css'}[path])
  if path=='/health':return self.send(200,{'status':'ok','mode':'sandbox'})
  if path=='/api/options':return self.send(200,{'services':SERVICES,'states':sorted(STATES)})
  with db() as c:
   actor=self.actor(c)
   if path=='/api/staff' and actor=='staff':
    return self.send(200,{'providers':[public_provider(dict(x)) for x in c.execute('SELECT * FROM providers')],'jobs':[dict(x) for x in c.execute('SELECT * FROM jobs')],'audit':[dict(x) for x in c.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100')]})
   if path=='/api/provider' and actor.startswith('PR-'):
    return self.send(200,{'provider':public_provider(read(c,'providers',actor)),'offers':[dict(x) for x in c.execute("SELECT id,brand,service,state,zip,requested,cost,status FROM jobs WHERE provider_id=? AND status IN ('offered','assigned','in_progress')",(actor,))]})
  self.send(403,{'error':'Access denied'})
 def do_POST(self):
  try:
   require(self.headers.get('Content-Type','').split(';')[0]=='application/json','JSON required')
   n=int(self.headers.get('Content-Length','0'));require(0<n<=8192,'Invalid request size');d=json.loads(self.rfile.read(n));require(isinstance(d,dict),'Object required')
   with db() as c:
    c.execute('BEGIN IMMEDIATE');result=route(c,urlparse(self.path).path,d,self.actor(c))
   self.send(200,result)
  except (Problem,ValueError,sqlite3.IntegrityError) as e:self.send(400,{'error':str(e) if isinstance(e,Problem) else 'Invalid or duplicate data'})
  except Exception:self.send(500,{'error':'Server error'})
if __name__=='__main__':
 if os.environ.get('OPS_MODE')!='sandbox' or len(ADMIN)<24:raise SystemExit('Sandbox only: set OPS_MODE=sandbox and OPS_ADMIN_TOKEN of at least 24 characters')
 init();ThreadingHTTPServer(('127.0.0.1',int(os.environ.get('PORT','8080'))),Handler).serve_forever()
