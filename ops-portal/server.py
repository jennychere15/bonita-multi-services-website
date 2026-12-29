"""BMS/QNP closed-pilot operations portal. Evidence ledger only; no payment writes."""
import os, json, sqlite3, secrets, hashlib, hmac, re, time, base64, threading, shutil, tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from contextlib import closing
from datetime import date, datetime, timezone
from urllib.parse import urlparse
import integrations
import bms_network
import bms_auth

BASE=Path(__file__).parent
DB=os.environ.get('OPS_DB',str(BASE/'sandbox.sqlite3'))
ADMIN=os.environ.get('OPS_ADMIN_TOKEN','')
OWNER=os.environ.get('OPS_OWNER_TOKEN','')
MODE=os.environ.get('OPS_MODE','sandbox')
MERCHANTS={b:os.environ.get('OPS_'+b+'_STRIPE_ACCOUNT','') for b in ('BMS','QNP')}
# The closed pilot may be deployed with a clean persistent database; intake is staff-only.
# Existing sandbox data and keys are never reused in pilot mode.

STATES=set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
SERVICES={
 'QNP':['Mobile notary','Remote online notary','Loan signing','Apostille coordination','Document courier','Translation','Document administration','Print services','Wedding officiant'],
 'BMS':['Tax preparation','Bookkeeping','Business consulting','Administrative support','Cleaning','Moving','Translation','Event services','Wedding officiant','Photography','Marketing','Web services','Corporate lodging','Office rental']+list(bms_network.BMS_CATEGORIES)}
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
class ManagedConnection(sqlite3.Connection):
 # The standard SQLite context manager commits/rolls back but does not close.
 # Release the connection on both success and failure; preserve transaction semantics.
 def __exit__(self, exc_type, exc_value, traceback):
  try:return super().__exit__(exc_type, exc_value, traceback)
  finally:self.close()
def db():
 c=sqlite3.connect(DB,timeout=10,factory=ManagedConnection);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA busy_timeout=10000');return c
def init():
 with db() as c:
  c.executescript("""
 CREATE TABLE IF NOT EXISTS providers(id TEXT PRIMARY KEY,brand TEXT,company TEXT,email TEXT,service TEXT,state TEXT,zip TEXT,status TEXT DEFAULT 'applied',expiry TEXT,rate INTEGER,approved_ref TEXT,token_hash TEXT,UNIQUE(brand,email,service,state,zip));
 CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,brand TEXT,service TEXT,state TEXT,zip TEXT,contact TEXT,email TEXT,requested TEXT,scope TEXT,status TEXT DEFAULT 'request',provider_id TEXT REFERENCES providers(id),quote INTEGER,cost INTEGER,fees INTEGER,payment_ref TEXT,payment INTEGER,qa_ref TEXT,payout_ref TEXT,approval_ref TEXT);
 CREATE UNIQUE INDEX IF NOT EXISTS payment_unique ON jobs(brand,payment_ref) WHERE payment_ref IS NOT NULL;
 CREATE UNIQUE INDEX IF NOT EXISTS payout_unique ON jobs(brand,payout_ref) WHERE payout_ref IS NOT NULL;
 CREATE TABLE IF NOT EXISTS job_offers(id INTEGER PRIMARY KEY,job_id TEXT NOT NULL REFERENCES jobs(id),provider_id TEXT NOT NULL REFERENCES providers(id),status TEXT NOT NULL DEFAULT 'pending',responded_at TEXT,UNIQUE(job_id,provider_id));
 CREATE UNIQUE INDEX IF NOT EXISTS one_offer_winner ON job_offers(job_id) WHERE status='winner';
 CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,at TEXT DEFAULT CURRENT_TIMESTAMP,entity TEXT,action TEXT,actor TEXT);
 CREATE TABLE IF NOT EXISTS environment_binding(id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL, bms TEXT NOT NULL,qnp TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS financial_events(id INTEGER PRIMARY KEY,job_id TEXT NOT NULL REFERENCES jobs(id),kind TEXT NOT NULL,brand TEXT NOT NULL,reference TEXT NOT NULL,amount INTEGER NOT NULL,actor TEXT NOT NULL,at TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(kind,brand,reference));
 """)
  for table, cols in {'providers':{'token_expires':'INTEGER','available':'INTEGER NOT NULL DEFAULT 1','business_phone':'TEXT','credential_type':'TEXT','credential_authority':'TEXT','declared_expiry':'TEXT','verification_source':'TEXT','verified_at':'TEXT','verification_ref':'TEXT','handbook_ack':'TEXT'},'jobs':{'merchant_account':'TEXT','hold_reason':'TEXT','prior_status':'TEXT','payment_verified_at':'TEXT','final_check_ref':'TEXT','dispatch_scope':'TEXT'}}.items():
   existing={r['name'] for r in c.execute('PRAGMA table_info('+table+')')}
   for k,v in cols.items():
    if k not in existing:c.execute('ALTER TABLE '+table+' ADD COLUMN '+k+' '+v)
  bms_network.init(c)
  bms_auth.init(c)
  integrations.init(c)
  binding=c.execute('SELECT mode,bms,qnp FROM environment_binding WHERE id=1').fetchone()
  expected=(MODE,MERCHANTS['BMS'],MERCHANTS['QNP'])
  if binding:require(tuple(binding)==expected,'Database belongs to another environment or merchant configuration')
  else:
   if MODE=='pilot':require(c.execute('SELECT (SELECT COUNT(*) FROM providers)+(SELECT COUNT(*) FROM jobs)').fetchone()[0]==0,'Pilot must start with a new empty database')
   c.execute('INSERT INTO environment_binding VALUES(1,?,?,?)',expected)
BACKUP_STATUS='not_run'
BACKUP_LOCK=threading.Lock()
def backup_verify():
 """Create a consistent SQLite snapshot, restore-check a temporary copy, rotate 7 daily slots."""
 global BACKUP_STATUS
 with BACKUP_LOCK:
  directory=Path(DB).parent/'backups';directory.mkdir(mode=0o700,exist_ok=True)
  target=directory/('day-'+str(datetime.now(timezone.utc).weekday())+'.sqlite3')
  fd,tmp=tempfile.mkstemp(prefix='.snapshot-',dir=directory);os.close(fd)
  restore=None
  try:
   require(shutil.disk_usage(directory).free>max(Path(DB).stat().st_size*3,5*1024*1024),'Insufficient backup disk space')
   with closing(db()) as src, closing(sqlite3.connect(tmp)) as dest:
    src.backup(dest)
   fd,restore=tempfile.mkstemp(prefix='.restore-check-',dir=directory);os.close(fd)
   shutil.copyfile(tmp,restore)
   with closing(sqlite3.connect(restore)) as c:
    require(c.execute('PRAGMA integrity_check').fetchone()[0]=='ok','Backup integrity check failed')
    require(tuple(c.execute('SELECT mode,bms,qnp FROM environment_binding WHERE id=1').fetchone())==(MODE,MERCHANTS['BMS'],MERCHANTS['QNP']),'Backup environment mismatch')
    c.execute('SELECT COUNT(*) FROM jobs').fetchone();c.execute('SELECT COUNT(*) FROM providers').fetchone()
    marker=c.execute("SELECT value FROM bms_auth_state WHERE key='key_digest'").fetchone()
    if marker:
     for key in (Path(DB).parent/'bms-mfa.key',directory/'bms-mfa.key'):
      require(key.is_file() and not key.is_symlink() and key.stat().st_mode & 0o077==0 and hashlib.sha256(key.read_bytes()).hexdigest()==marker[0],'MFA key restore check failed')
   os.replace(tmp,target);BACKUP_STATUS='verified';return target
  except Exception:
   BACKUP_STATUS='failed';raise
  finally:
   for path in (tmp,restore):
    if path and os.path.exists(path):os.unlink(path)
def dispatch_deadline_daemon():
 while True:
  time.sleep(30)
  try:
   with db() as c:
    c.execute('BEGIN IMMEDIATE');bms_network.sweep(c,int(time.time()),audit);bms_auth.prune(c)
  except Exception:print('Dispatch expiry check failed; review portal',flush=True)

def backup_daemon():
 while True:
  time.sleep(12*60*60)
  try:backup_verify();print('Daily snapshot restore-check verified',flush=True)
  except Exception:print('Snapshot verification failed; review disk and backup status',flush=True)

# Failed bearer-authentication limiter. Bounded per immediate connection peer;
# hosting-edge identity and comprehensive abuse protection require separate review.
AUTH_FAILURES={}
AUTH_LOCK=threading.Lock()
def auth_limited(peer):
 now=time.monotonic()
 with AUTH_LOCK:
  count,until=AUTH_FAILURES.get(peer,(0,0))
  if until<=now:AUTH_FAILURES.pop(peer,None);return False
  return count>=20
def auth_failed(peer):
 now=time.monotonic()
 with AUTH_LOCK:
  count,until=AUTH_FAILURES.get(peer,(0,now+60))
  if until<=now:count,until=0,now+60
  if len(AUTH_FAILURES)>=1024 and peer not in AUTH_FAILURES:AUTH_FAILURES.pop(next(iter(AUTH_FAILURES)))
  AUTH_FAILURES[peer]=(count+1,until)

def financial(c,j,kind,ref,amount,actor):
 c.execute('INSERT INTO financial_events(job_id,kind,brand,reference,amount,actor) VALUES(?,?,?,?,?,?)',(j['id'],kind,j['brand'],ref,amount,actor+':'+c.bms_account_id if getattr(c,'bms_account_id',None) else actor))
def audit(c,e,a,actor):
 row=c.execute('INSERT INTO audit(entity,action,actor) VALUES(?,?,?)',(e,a,actor+':'+c.bms_account_id if getattr(c,'bms_account_id',None) else actor));integrations.event(c,e,a,actor,row.lastrowid)
def read(c,table,id):
 row=c.execute(f'SELECT * FROM {table} WHERE id=?',(id,)).fetchone();require(row is not None,'Not found');return dict(row)
def scoped_path(path):
 parts=path.strip('/').split('/')
 brand=parts[0].upper() if parts[0] in ('bms','qnp') else None
 return brand,('/'+'/'.join(parts[1:]) if brand else path)
def scoped_actor(c,actor,brand):
 if brand and actor.startswith('PR-') and read(c,'providers',actor)['brand']!=brand:return 'public'
 return actor
def guard_brand(c,brand,path,d,actor):
 if path in ('/api/enrollment/review','/api/customer/review'):
  require(brand=='BMS' and actor=='owner','BMS owner access required')
 if not brand:
  # Once the BMS migration starts, unscoped protected routes may not read or modify BMS.
  if bms_auth.configured(c):
   target=d.get('brand')
   if path in ('/api/job','/api/provider/respond'):target=read(c,'jobs',clean(d,'id'))['brand']
   elif path in ('/api/provider/credential-review','/api/provider/approve','/api/provider/renew','/api/provider/suspend'):target=read(c,'providers',clean(d,'id'))['brand']
   require(target!='BMS','Use the dedicated BMS portal')
  return
 if actor=='public' and path not in ('/api/public-apply','/api/apply','/api/request','/api/public-request'):raise Problem('Access denied')
 if path in ('/api/apply','/api/public-apply','/api/request','/api/public-request'):
  require(d.get('brand')==brand,'This portal accepts only its own company records')
 elif path=='/api/job' or path=='/api/provider/respond':
  require(read(c,'jobs',clean(d,'id'))['brand']==brand,'Job belongs to another company')
 elif path in ('/api/provider/credential-review','/api/provider/approve','/api/provider/renew','/api/provider/suspend'):
  require(read(c,'providers',clean(d,'id'))['brand']==brand,'Provider belongs to another company')
def brand_page(path,brand):
 name=integrations.BRANDS[brand]; slug=brand.lower(); home='https://'+('bonitamultiservices.com' if brand=='BMS' else 'quicknotarypublic.com')
 desc='Business, administrative and professional support' if brand=='BMS' else 'Notary, apostille and document services'
 if path=='/':
  return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{name} | Service network</title><link rel="stylesheet" href="/style.css"></head><body class="welcome {slug}"><header class="welcome-header"><div class="welcome-bar"><a class="single-logo" href="{home}/"><img src="/{slug}-logo.jpg" alt="{name}"></a><a class="sign-link" href="/{slug}/workspace">Staff sign in →</a></div></header><main class="welcome-main"><section class="welcome-hero"><div class="hero-copy"><h1>{desc}</h1><p>Request assistance or join our nationwide independent provider network. Service availability and qualifications are confirmed before booking.</p><a class="welcome-button hero-action" href="/{slug}/request">Request a service →</a></div></section><section class="route-card single-card"><h2>Join our provider network</h2><p>Tell us about your qualifications, business and service area.</p><a class="welcome-button" href="/{slug}/enroll">Start application →</a><a class="text-link" href="/{slug}/provider">Already approved? Provider sign in →</a></section></main><footer><strong>{name}</strong><span><a href="{home}/contact.html">Contact us</a></span></footer></body></html>"""
 html=(BASE/'index.html').read_text()
 other='qnp' if slug=='bms' else 'bms'
 html=re.sub(r'<div class="logo"><img src="/'+other+r'-logo.jpg"[^>]*></div>','',html)
 html=html.replace('BMS &amp; QNP | Operations center',name+' | Operations center').replace('Bonita Multi-Services · Quick Notary Public',name).replace('BMS &amp; QNP',name).replace('Bonita Multi-Services LLC</strong> · <strong>Quick Notary Public LLC',name).replace('for BMS and QNP','for '+name).replace('href="/"','href="/'+slug+'/"').replace('class="private-area"','class="private-area '+slug+'"')
 # The legacy fallback links are hidden in branded pages rather than advertising the other company.
 html=re.sub(r'<a href="https://'+('quicknotarypublic.com' if brand=='BMS' else 'bonitamultiservices.com')+r'/[^"]*">[^<]*</a>','',html)
 if brand=='QNP':html=html.replace('eligibility before assignments. .','eligibility before assignments. <a href="https://quicknotarypublic.com/contact.html">Contact us about privacy</a>.')
 if path=='/request':html=html.replace('Consent to contact the customer has been obtained. No confidential documents or financial data.','I am authorized to request this service. I authorize this company to contact me about the request and to share necessary details only with a confirmed selected provider. I will not submit confidential documents or financial data.' if brand=='BMS' else 'I authorize this company to contact me about my request. I will not submit confidential documents or financial data.')
 return html
def public_provider(p):
 result={k:v for k,v in p.items() if k not in ('token_hash','token_expires')}
 regulated={'Mobile notary','Remote online notary','Loan signing','Tax preparation','Wedding officiant'}
 flags=[]
 if p['service'] in regulated and not all(p.get(k) for k in ('credential_type','credential_authority','declared_expiry')):flags.append('Credential information incomplete')
 if p.get('declared_expiry') and p['declared_expiry']<date.today().isoformat():flags.append('Declared credential expired')
 if not p.get('business_phone'):flags.append('Business phone missing')
 if not p.get('verified_at'):flags.append('Issuing authority review pending')
 if p.get('expiry') and p['expiry']<date.today().isoformat():flags.append('Approval expired')
 if p['brand']=='BMS':flags.extend(bms_network.screening(p))
 result['screening_flags']=flags
 return result
def valid_email(d):
 v=clean(d,'email').lower();require(re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',v),'Invalid email');return v
def coverage(d):
 brand=enum(d,'brand',SERVICES); service=enum(d,'service',SERVICES[brand]);state=enum(d,'state',STATES);z=clean(d,'zip',5);require(re.fullmatch(r'\d{5}',z),'ZIP must be five digits')
 require(service!='Office rental' or (state=='FL' and z=='34135'),'Office rental is local only')
 return brand,service,state,z
def eligible(p,j,c=None):
 valid=p['status']=='active' and p['available']==1 and bool(p['expiry']) and p['expiry']>=date.today().isoformat() and all(p[k]==j[k] for k in ('brand','service','state','zip')) and p['rate']==j['cost']
 if p['brand']=='BMS':valid=valid and bms_network.ready(p) and (c is None or not bms_network.same_window_conflict(c,p,j) and (not bms_auth.configured(c) or bms_auth.provider_ready(c,p['id'])))
 return valid
def applicant_values(d):
 for key in ('business_phone','credential_type','credential_authority','declared_expiry'):require(isinstance(d.get(key,''),str),'Invalid '+key)
 phone=d.get('business_phone','').strip();require(not phone or re.fullmatch(r'[+0-9(). -]{7,24}',phone),'Invalid business phone')
 typ=d.get('credential_type','').strip();authority=d.get('credential_authority','').strip();expiry=d.get('declared_expiry','').strip()
 require(len(typ)<=80 and len(authority)<=100,'Credential detail too long')
 if expiry:require(date.fromisoformat(expiry)>=date.today(),'Declared credential has expired')
 values={'business_phone':phone or None,'credential_type':typ or None,'credential_authority':authority or None,'declared_expiry':expiry or None}
 if d.get('brand')=='BMS':
  def optional(k,n):
   value=d.get(k,'');require(isinstance(value,str) and len(value.strip())<=n,'Invalid '+k);return value.strip() or None
  website=optional('business_website',200)
  if website:
   u=urlparse(website);require(u.scheme=='https' and u.hostname and not u.username and not u.password,'Business website must be HTTPS')
  insurance=optional('insurance_declared',40);require(not insurance or insurance in ('Insured','Not insured','To discuss'),'Invalid insurance declaration')
  values.update(contact_name=optional('contact_name',120),business_website=website,insurance_declared=insurance,application_notes=optional('application_notes',300))
 return values
def applicant_details(c,id,d):
 values=applicant_values(d)
 c.execute('UPDATE providers SET '+','.join(k+'=?' for k in values)+' WHERE id=?',(*values.values(),id))

def quarantine_enrollment(c,d,company,email,b,s,st,z):
 # Public submissions remain outside the provider roster and integration outbox.
 values=applicant_values(d)
 values.update(brand=b,service=s,state=st,zip=z,company=company,email=email,consent=True)
 key=bms_network.digest([email,s,st,z])
 email_hash=bms_network.digest(email)
 if c.execute('SELECT 1 FROM providers WHERE brand=? AND email=? AND service=? AND state=? AND zip=?',(b,email,s,st,z)).fetchone():
  return
 if c.execute('SELECT 1 FROM bms_enrollment_review WHERE identity_key=?',(key,)).fetchone():return
 require(c.execute('SELECT COUNT(*) FROM bms_enrollment_review').fetchone()[0]<1000,'Enrollment is temporarily at capacity; contact BMS')
 require(c.execute("SELECT COUNT(*) FROM bms_enrollment_review WHERE email_hash=? AND created_at>=datetime('now','-1 day')",(email_hash,)).fetchone()[0]<5,'Daily enrollment limit reached; contact BMS')
 id=uid('EN')
 c.execute('INSERT INTO bms_enrollment_review(id,identity_key,payload,email_hash) VALUES(?,?,?,?)',(id,key,json.dumps(values),email_hash))

def review_enrollment(c,d,actor):
 require(actor=='owner','BMS owner access required')
 require(set(d)<={'id','action','reference','verified'},'Invalid review data')
 id=clean(d,'id');action=enum(d,'action',['accept','discard'])
 record=c.execute('SELECT payload FROM bms_enrollment_review WHERE id=?',(id,)).fetchone()
 require(record is not None,'Application already reviewed or not found')
 if action=='discard':
  c.execute('DELETE FROM bms_enrollment_review WHERE id=?',(id,));audit(c,id,'enrollment_discarded',actor);return {'message':'Unverified application discarded.'}
 require(d.get('verified') is True,'Confirm direct contact identity and permission before CRM sync')
 ref=clean(d,'reference',160)
 v=json.loads(record['payload']);b,s,st,z=coverage(v);email=valid_email(v);company=clean(v,'company')
 require(b=='BMS','BMS review only')
 rows=c.execute('SELECT id,company,email FROM providers WHERE brand=? AND service=? AND state=? AND zip=?',(b,s,st,z)).fetchall()
 existing=next((r for r in rows if r['email']==email),None)
 if existing:
  require(bms_network.normalize(existing['company'])==bms_network.normalize(company),'Existing identity mismatch; reconcile manually')
  c.execute('DELETE FROM bms_enrollment_review WHERE id=?',(id,));audit(c,id,'enrollment_duplicate_reviewed',actor);return {'message':'Existing provider retained. No duplicate or new notification.'}
 require(not any(bms_network.normalize(r['company'])==bms_network.normalize(company) for r in rows),'Similar business already exists; reconcile contact manually')
 pid=uid('PR')
 c.execute('INSERT INTO providers(id,brand,company,email,service,state,zip) VALUES(?,?,?,?,?,?,?)',(pid,b,company,email,s,st,z))
 # Normalized nullable optional fields are reconstructed only after contact verification.
 applicant_details(c,pid,{k:(value if value is not None else '') for k,value in v.items()})
 c.execute('DELETE FROM bms_enrollment_review WHERE id=?',(id,))
 audit(c,id,'enrollment_contact_verified:'+ref,actor)
 audit(c,pid,'applied',actor)
 return {'id':pid,'message':'Contact verified and application queued for CRM review. Not approved or eligible for dispatch.'}

def open_job_match(c,b,email,s,st,z,requested,scope):
 return next((x for x in c.execute("SELECT id,requested,scope FROM jobs WHERE brand=? AND email=? AND service=? AND state=? AND zip=? AND status NOT IN ('cancelled','reconciled')",(b,email,s,st,z)) if bms_network.normalize(x['scope'])==bms_network.normalize(scope) and bms_network.normalize(x['requested'])==bms_network.normalize(requested)),None)

def quarantine_customer(c,d,b,s,st,z,contact,email,requested,scope,phone,key):
 # Normalize duplicate identities independently of the client retry key. No live writes to CRM or ledger.
 payload=dict(brand=b,service=s,state=st,zip=z,contact=contact,email=email,requested=requested,scope=scope,intake_phone=phone,consent=True)
 hashed=bms_network.digest(payload)
 identity=bms_network.digest([email,s,st,z,bms_network.normalize(requested),bms_network.normalize(scope)])
 previous=c.execute('SELECT payload_hash FROM bms_customer_submissions WHERE submission_key=?',(key,)).fetchone()
 if previous:
  require(previous['payload_hash']==hashed,'Submission key conflict')
  return
 # Keep a replay marker for both duplicate and new submissions, without returning a private ID.
 existing=c.execute('SELECT id FROM bms_customer_review WHERE identity_key=?',(identity,)).fetchone()
 existing=existing or open_job_match(c,b,email,s,st,z,requested,scope)
 if existing:
  c.execute('INSERT INTO bms_customer_submissions(submission_key,payload_hash,entity) VALUES(?,?,?)',(key,hashed,existing['id']))
  return
 require(c.execute('SELECT COUNT(*) FROM bms_customer_review').fetchone()[0]<1000,'Intake is temporarily at capacity; please contact BMS')
 email_hash=bms_network.digest(email)
 require(c.execute("SELECT COUNT(*) FROM bms_customer_review WHERE email_hash=? AND created_at>=datetime('now','-1 day')",(email_hash,)).fetchone()[0]<5,'Daily request limit reached; please contact BMS')
 id=uid('CR')
 c.execute('INSERT INTO bms_customer_review(id,identity_key,payload,email_hash) VALUES(?,?,?,?)',(id,identity,json.dumps(payload),email_hash))
 c.execute('INSERT INTO bms_customer_submissions(submission_key,payload_hash,entity) VALUES(?,?,?)',(key,hashed,id))

def review_customer(c,d,actor):
 require(actor=='owner','BMS owner access required')
 require(set(d)<={'id','action','reference','verified'},'Invalid review data')
 id=clean(d,'id');action=enum(d,'action',['accept','discard'])
 record=c.execute('SELECT payload FROM bms_customer_review WHERE id=?',(id,)).fetchone()
 require(record is not None,'Request already reviewed or not found')
 if action=='discard':
  c.execute('DELETE FROM bms_customer_review WHERE id=?',(id,));audit(c,id,'customer_request_discarded',actor);return {'message':'Unverified request discarded.'}
 require(d.get('verified') is True,'Confirm customer identity, request authority and contact permission before CRM sync')
 ref=clean(d,'reference',160);v=json.loads(record['payload']);b,s,st,z=coverage(v);require(b=='BMS','BMS review only')
 email=valid_email(v);contact=clean(v,'contact');requested=clean(v,'requested',80);scope=clean(v,'scope',300);phone=clean(v,'intake_phone',24)
 old=open_job_match(c,b,email,s,st,z,requested,scope)
 if old:
  c.execute('DELETE FROM bms_customer_review WHERE id=?',(id,));audit(c,id,'customer_request_duplicate_review',actor);return {'message':'Existing open request retained; no duplicate.'}
 jid=uid('BMS')
 c.execute('INSERT INTO jobs(id,brand,service,state,zip,contact,email,requested,scope,intake_phone) VALUES(?,?,?,?,?,?,?,?,?,?)',(jid,b,s,st,z,contact,email,requested,scope,phone))
 c.execute('DELETE FROM bms_customer_review WHERE id=?',(id,))
 audit(c,id,'customer_contact_verified:'+ref,actor);audit(c,jid,'request',actor)
 return {'id':jid,'message':'Verified request released for CRM and scope review. No booking, payment or assignment is confirmed.'}

def broadcast(c,j,actor,scope=None):
 ps=[dict(p) for p in c.execute("SELECT * FROM providers WHERE brand=? AND service=? AND state=? AND zip=? AND status='active' AND available=1 AND rate=?",(j['brand'],j['service'],j['state'],j['zip'],j['cost']))]
 ps=[p for p in ps if eligible(p,j,c)]
 if not ps:
  if j['brand']=='BMS':audit(c,j['id'],'dispatch_no_eligible_providers',actor)
  return 0
 c.execute("DELETE FROM job_offers WHERE job_id=?",(j['id'],))
 expires=int(time.time())+bms_network.OFFER_SECONDS if j['brand']=='BMS' else None
 c.executemany("INSERT INTO job_offers(job_id,provider_id,round_token,expires_at) VALUES(?,?,?,?)",[(j['id'],p['id'],secrets.token_urlsafe(18),expires) for p in ps])
 c.execute("UPDATE jobs SET provider_id=NULL,status='offered',dispatch_scope=? WHERE id=?",(scope or j.get('dispatch_scope') or j['service'],j['id']))
 audit(c,j['id'],'broadcast',actor);return len(ps)
def route(c,path,d,actor):
 if path=='/api/enrollment/review':
  return review_enrollment(c,d,actor)
 if path=='/api/customer/review':
  return review_customer(c,d,actor)
 if path=='/api/public-apply' and d.get('brand')=='BMS':
  require(bms_network.enrollment_enabled(MODE),'BMS self-service enrollment is not yet open')
 if path=='/api/public-request' and d.get('brand')=='BMS':
  require(bms_network.enabled(MODE),'BMS customer intake is not yet open')
 if MODE=='pilot' and path in ('/api/apply','/api/request'):
  require(actor in ('staff','owner'),'Closed pilot: staff-assisted intake only')

 if path=='/api/public-apply':
  require(actor=='public','Use staff intake when signed in')
  require(not d.get('website_extra'),'Invalid application')
  require(set(d)<=set(('brand service state zip consent company email website_extra business_phone credential_type credential_authority declared_expiry'+(' contact_name business_website insurance_declared application_notes' if d.get('brand')=='BMS' else '')).split()),'Only basic business contact and coverage details accepted')
  require(c.execute("SELECT COUNT(*) FROM audit WHERE action=? AND at>=datetime('now','-1 day')",("bms_public_application_attempt" if d.get("brand")=="BMS" and MODE=="pilot" else "public_application_attempt",)).fetchone()[0]<200,'Application limit reached; please contact the company directly')
  b,s,st,z=coverage(d);require(s!='Office rental','Office rental is not a nationwide provider category')
  require(d.get('consent') is True,'Consent required');email=valid_email(d);company=clean(d,'company')
  if b=='BMS':
   clean(d,'contact_name',120);clean(d,'business_phone',24)
   if MODE=='pilot':
    audit(c,uid('IN'),'bms_public_application_attempt','public')
    quarantine_enrollment(c,d,company,email,b,s,st,z)
    return {'message':'Application received for contact and qualification review. Do not send sensitive documents. No approval or assignment is guaranteed.'}
   # Similar business + identical service/territory with changed contact needs review, not a second active provider.
   similar=c.execute('SELECT company,email FROM providers WHERE brand=? AND service=? AND state=? AND zip=?',(b,s,st,z)).fetchall()
   if any(bms_network.normalize(x['company'])==bms_network.normalize(company) and x['email']!=email for x in similar):
    return {'message':'Application needs a contact review. Please contact BMS securely to confirm any existing record; no approval or assignment is guaranteed.'}
  id=uid('PR');audit(c,id,'public_application_attempt','public')
  result=c.execute('INSERT OR IGNORE INTO providers(id,brand,company,email,service,state,zip) VALUES(?,?,?,?,?,?,?)',(id,b,company,email,s,st,z))
  if result.rowcount:applicant_details(c,id,d);audit(c,id,'applied_unverified','public')
  return {'message':'Application received for review. We will contact you if additional verification is needed. No assignment or approval is guaranteed.'}
 if path=='/api/apply':
  b,s,st,z=coverage(d);require(d.get('consent') is True,'Consent required');email=valid_email(d);company=clean(d,'company')
  old=c.execute('SELECT id FROM providers WHERE brand=? AND email=? AND service=? AND state=? AND zip=?',(b,email,s,st,z)).fetchone()
  if old:return {'message':'Application already on file; no duplicate created.'}
  id=uid('PR');c.execute('INSERT INTO providers(id,brand,company,email,service,state,zip) VALUES(?,?,?,?,?,?,?)',(id,b,company,email,s,st,z));applicant_details(c,id,d);audit(c,id,'applied',actor);return {'id':id,'message':'Application received; approval is not guaranteed.'}
 if path in ('/api/request','/api/public-request'):
  if path=='/api/public-request':
   require(actor=='public','Use staff intake when signed in')
   require(set(d)<=set(('brand service state zip consent contact email requested scope website_extra'+(' intake_phone submission_key' if d.get('brand')=='BMS' else '')).split()),'Only non-sensitive inquiry details accepted')
   require(not d.get('website_extra'),'Invalid inquiry')
   attempt='bms_public_request_attempt' if d.get('brand')=='BMS' and MODE=='pilot' else 'public_request_attempt'
   require(c.execute("SELECT COUNT(*) FROM audit WHERE action=? AND at>=datetime('now','-1 day')",(attempt,)).fetchone()[0]<200,'Inquiry limit reached; contact the company directly')
   audit(c,uid('IN'),attempt,'public')
  b,s,st,z=coverage(d);require(d.get('consent') is True,'Consent required')
  contact=clean(d,'contact');email=valid_email(d);requested=clean(d,'requested',80);scope=clean(d,'scope',300)
  key=None;phone=None
  if b=='BMS' and path=='/api/public-request':
   phone=clean(d,'intake_phone',24);require(re.fullmatch(r'[+0-9(). -]{7,24}',phone),'Invalid phone')
   key=clean(d,'submission_key',64);require(re.fullmatch(r'[a-zA-Z0-9_-]{16,64}',key),'Invalid submission key')
   if MODE=='pilot':
    quarantine_customer(c,d,b,s,st,z,contact,email,requested,scope,phone,key)
    return {'message':'Request received for contact and scope review. No appointment, payment or assignment is confirmed.'}
   hashed=bms_network.digest({k:v for k,v in d.items() if k!='submission_key'})
   previous=c.execute('SELECT payload_hash FROM bms_submission_keys WHERE key=?',(key,)).fetchone()
   if previous:require(previous['payload_hash']==hashed,'Submission key conflict');return {'message':'Request received; no appointment or fee is confirmed.'}
  old=c.execute("SELECT id FROM jobs WHERE brand=? AND email=? AND service=? AND state=? AND zip=? AND requested=? AND scope=? AND status NOT IN ('cancelled','reconciled')",(b,email,s,st,z,requested,scope)).fetchone()
  if b=='BMS' and not old:
   old=next((x for x in c.execute("SELECT id,requested,scope FROM jobs WHERE brand=? AND email=? AND service=? AND state=? AND zip=? AND status NOT IN ('cancelled','reconciled')",(b,email,s,st,z)) if bms_network.normalize(x['scope'])==bms_network.normalize(scope) and bms_network.normalize(x['requested'])==bms_network.normalize(requested)),None)
  if key and old:c.execute('INSERT INTO bms_submission_keys VALUES(?,?,?)',(key,hashed,old['id']))
  if old:return {'message':'Matching open request already exists.'}
  id=uid(b);c.execute('INSERT INTO jobs(id,brand,service,state,zip,contact,email,requested,scope,intake_phone,intake_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(id,b,s,st,z,contact,email,requested,scope,phone,key));
  if key:c.execute('INSERT INTO bms_submission_keys VALUES(?,?,?)',(key,hashed,id))
  audit(c,id,'request',actor);return {'message':'Request received; no appointment or fee is confirmed.'} if path=='/api/public-request' else {'id':id,'message':'Request received; no appointment or fee is confirmed.'}
 if path=='/api/provider/handbook':
  require(actor.startswith('PR-'),'Provider access required');require(d.get('acknowledged') is True,'Acknowledgment required')
  p=read(c,'providers',actor)
  if p['brand']=='BMS':
   require(p['status'] in ('approved','active') and p['expiry']>=date.today().isoformat(),'Current owner approval required')
   require(d.get('agreement_acknowledged') is True and d.get('version')==bms_network.HANDBOOK_VERSION,'Current handbook and separately signed agreement acknowledgment required')
   require(p.get('verified_expiry') and p['verified_expiry']>=date.today().isoformat(),'Current credential review required')
   c.execute("UPDATE providers SET handbook_ack=CURRENT_TIMESTAMP,handbook_version=?,agreement_ack=CURRENT_TIMESTAMP,status='active' WHERE id=?",(bms_network.HANDBOOK_VERSION,actor));audit(c,actor,'onboarding_completed',actor)
  else:c.execute('UPDATE providers SET handbook_ack=CURRENT_TIMESTAMP WHERE id=?',(actor,));audit(c,actor,'handbook_acknowledged',actor)
  return {'acknowledged':True}
 if path=='/api/provider/availability':
  require(actor.startswith('PR-'),'Provider access required');require(type(d.get('available')) is bool,'Availability required')
  c.execute('UPDATE providers SET available=? WHERE id=?',(int(d['available']),actor));audit(c,actor,'availability_updated',actor);return {'available':d['available']}
 if path=='/api/provider/respond':
  require(actor.startswith('PR-'),'Provider access required');j=read(c,'jobs',clean(d,'id'))
  offer=c.execute('SELECT * FROM job_offers WHERE job_id=? AND provider_id=?',(j['id'],actor)).fetchone()
  if offer:
   action=enum(d,'action',['accept','decline'])
   if j['brand']=='BMS':
    require(d.get('offer_token') and d['offer_token']==offer['round_token'],'Offer round no longer available')
    if offer['status'] in ('winner','backup') and action=='accept' and j['status'] in ('assigned','in_progress'):return {'status':offer['status']}
    if offer['status']=='declined' and action=='decline':return {'status':'declined'}
    require(offer['expires_at'] and offer['expires_at']>int(time.time()),'Offer window has expired')
   require(j['status'] in ('offered','assigned') and offer['status']=='pending','Offer not available')
   p=read(c,'providers',actor);require(eligible(p,j,c),'Provider not eligible')
   status='declined' if action=='decline' else ('winner' if j['status']=='offered' else 'backup')
   c.execute("UPDATE job_offers SET status=?,responded_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",(status,offer['id']))
   if status=='winner':c.execute("UPDATE jobs SET provider_id=?,status='assigned' WHERE id=?",(actor,j['id']))
   if status=='declined' and j['status']=='offered' and not c.execute("SELECT 1 FROM job_offers WHERE job_id=? AND status='pending'",(j['id'],)).fetchone():c.execute("UPDATE jobs SET status='paid' WHERE id=?",(j['id'],))
   audit(c,j['id'],'broadcast_'+status,actor);return {'status':status}
  require(j['brand']!='BMS' and j['provider_id']==actor and j['status']=='offered','Offer not available')
  p=read(c,'providers',actor);require(p['status']=='active' and p['expiry']>=date.today().isoformat(),'Provider not eligible')
  action=enum(d,'action',['accept','decline']);status='assigned' if action=='accept' else 'paid'
  c.execute('UPDATE jobs SET status=?,provider_id=? WHERE id=?',(status,actor if action=='accept' else None,j['id']));audit(c,j['id'],action,actor);return {'status':status}
 require(actor in ('staff','owner'),'Staff access required')
 if path=='/api/provider/credential-review':
  require(actor in ('staff','owner'),'Staff access required');p=read(c,'providers',clean(d,'id'));require(p['status']=='applied','Applicant must be pending')
  source=clean(d,'source',250);parsed=urlparse(source);require(parsed.scheme=='https' and parsed.hostname and not parsed.username and not parsed.password,'Official HTTPS registry or issuer URL required')
  require(d.get('reviewed') is True,'Reviewer must confirm checking issuing authority')
  ref=clean(d,'reference',160)
  reviewed_expiry=None
  if p['brand']=='BMS':
   require(d.get('scope_and_jurisdiction_verified') is True,'Confirm qualification and jurisdiction')
   reviewed_expiry=clean(d,'verified_expiry',10);require(date.fromisoformat(reviewed_expiry)>=date.today(),'Verification expiry must be current')
   if p.get('declared_expiry'):require(reviewed_expiry<=p['declared_expiry'],'Verified expiry cannot exceed declared expiry')
  c.execute('UPDATE providers SET verification_source=?,verified_at=CURRENT_TIMESTAMP,verification_ref=?,verified_expiry=? WHERE id=?',(source,ref,reviewed_expiry,p['id']));audit(c,p['id'],'credential_reviewed',actor);return {'status':'review_recorded','message':'Reviewer evidence recorded; not provider activation.'}
 if path=='/api/provider/approve':
  require(actor=='owner','Owner approval required');p=read(c,'providers',clean(d,'id'));require(p['status']=='applied','Already reviewed');require(all(d.get(x) is True for x in ('credentials','agreement','insurance','payout_ready','owner_approved')),'All review gates required')
  if MODE=='pilot' or p['brand']=='BMS':require(p['verification_source'] and p['verified_at'],'Record official credential review evidence before approval')
  expiry=clean(d,'expiry',10);require(date.fromisoformat(expiry)>=date.today(),'Credential expiry must be current')
  if MODE=='pilot' and p.get('declared_expiry'):require(expiry<=p['declared_expiry'],'Review expiry cannot exceed declared credential expiration')
  if p['brand']=='BMS':require(p.get('verified_expiry') and expiry<=p['verified_expiry'],'Approval cannot exceed independently reviewed expiry')
  ref=clean(d,'reference');rate=cents(d,'rate');t=secrets.token_urlsafe(32)
  stage='approved' if p['brand']=='BMS' else 'active'
  c.execute("UPDATE providers SET status=?,expiry=?,rate=?,approved_ref=?,token_hash=?,token_expires=? WHERE id=?",(stage,expiry,rate,ref,tokenhash(t),int(time.time())+7*86400,p['id']));audit(c,p['id'],'approved',actor);return {'id':p['id'],'provider_token':t,'message':('One-time MFA enrollment invitation, expires in 7 days; deliver securely only to the verified provider, with their provider reference.' if p['brand']=='BMS' and bms_auth.configured(c) else 'One-time shown access token, expires in 7 days; deliver securely only to the approved provider.')}
 if path=='/api/provider/renew':
  require(actor=='owner','Owner approval required');p=read(c,'providers',clean(d,'id'));require(p['status'] in ('active','approved') and p['expiry']>=date.today().isoformat(),'Provider not eligible')
  if p['brand']=='BMS' and bms_auth.configured(c):
   require(not bms_auth.provider_ready(c,p['id']),'Revoke the individual account first if recovery is required')
   c.execute('DELETE FROM bms_auth_setup WHERE identifier=?',(p['id'],))
  t=secrets.token_urlsafe(32);c.execute('UPDATE providers SET token_hash=?,token_expires=? WHERE id=?',(tokenhash(t),int(time.time())+7*86400,p['id']));audit(c,p['id'],'token_renewed',actor);return {'provider_token':t,'id':p['id']}
 if path=='/api/provider/suspend':
  p=read(c,'providers',clean(d,'id'));require(p['status'] in ('active','approved'),'Not active');c.execute("UPDATE providers SET status='suspended',token_hash=NULL WHERE id=?",(p['id'],));audit(c,p['id'],'suspended',actor);return {'status':'suspended'}
 if path=='/api/job':
  j=read(c,'jobs',clean(d,'id'));action=enum(d,'action',['quote','verify_payment','offer','broadcast','reassign','start','complete','approve_payout','record_payout','cancel','hold','release_hold'])
  st=j['status'];id=j['id']
  if j['brand']=='BMS':
   require(action!='offer','BMS uses broadcast; one-at-a-time offers are disabled')
  if action in ('approve_payout','record_payout','release_hold'):require(actor=='owner','Owner access required')
  if action=='hold':
   require(st in ('paid','offered','assigned','in_progress','qa_complete','payout_approved','reconciled'),'No paid job to hold')
   c.execute("UPDATE jobs SET hold_reason=?,prior_status=?,status='held' WHERE id=?",(clean(d,'reference'),st,id));audit(c,id,'hold',actor);return {'status':'held'}
  if action=='release_hold':
   require(st=='held' and d.get('no_dispute') is True and d.get('settled') is True,'Settlement and case resolution required')
   prior=j['prior_status'];require(prior in ('paid','offered','assigned','in_progress','qa_complete','payout_approved','reconciled'),'Invalid prior state')
   # A pre-payout approval is invalidated on hold; reconcile again. Already paid jobs remain settled historical records.
   new='qa_complete' if prior=='payout_approved' else prior
   financial(c,j,'hold_release',clean(d,'reference'),0,actor)
   c.execute("UPDATE jobs SET hold_reason=NULL,prior_status=NULL,status=?,approval_ref=CASE WHEN ?='qa_complete' THEN NULL ELSE approval_ref END WHERE id=?",(new,new,id));audit(c,id,'release_hold',actor);return {'status':new}

  if action=='quote':
   require(st=='request','Quote only a new request');q,co,f=[cents(d,k) for k in ('quote','cost','fees')];require(q>0 and q>=co+f,'Quote must cover direct costs');require(d.get('customer_agreed') is True and d.get('lawful_scope') is True,'Scope and customer acceptance required')
   c.execute("UPDATE jobs SET quote=?,cost=?,fees=?,status='quoted' WHERE id=?",(q,co,f,id))
  elif action=='verify_payment':
   require(st=='quoted','Quote first');ref=clean(d,'reference');require(d.get('brand')==j['brand'],'Merchant brand mismatch');p=cents(d,'amount');require(p==j['quote'],'Amount differs from quote')
   require(d.get('settled') is True and d.get('no_dispute') is True,'Verify available funds and no dispute before recording')
   account=clean(d,'merchant_account');require(account==MERCHANTS[j['brand']],'Actual Stripe account does not match approved brand')
   if MODE=='pilot':require(re.fullmatch(r'pi_[A-Za-z0-9]+',ref),'Enter the actual Stripe PaymentIntent reference')
   financial(c,j,'payment_verified',ref,p,actor)
   c.execute("UPDATE jobs SET payment_ref=?,payment=?,merchant_account=?,payment_verified_at=CURRENT_TIMESTAMP,status='paid' WHERE id=?",(ref,p,account,id))
   if d.get('auto_dispatch') is True:
    scope=clean(d,'dispatch_scope',250);require(d.get('scope_sanitized') is True,'Confirm non-sensitive broadcast scope')
    c.execute('UPDATE jobs SET dispatch_scope=? WHERE id=?',(scope,id));n=broadcast(c,read(c,'jobs',id),actor,scope)
    audit(c,id,'verify_payment',actor);return {'status':'offered' if n else 'paid','offer_count':n,'message':'No eligible providers; dispatch review needed' if not n else 'Broadcast queued'}
  elif action=='broadcast':
   require(st=='paid','Payment must be verified')
   scope=clean(d,'dispatch_scope',250) if d.get('dispatch_scope') else j.get('dispatch_scope') or j['service']
   if d.get('dispatch_scope'):require(d.get('scope_sanitized') is True,'Confirm non-sensitive broadcast scope')
   n=broadcast(c,j,actor,scope)
   if not n and j['brand']=='BMS':return {'status':'paid','offer_count':0,'message':'No eligible provider; dispatch exception recorded'}
   require(n,'No eligible providers match this territory and agreed rate');return {'status':'offered','offer_count':n}
  elif action=='reassign':
   require(st=='assigned','Only an unstarted confirmed job can be reassigned')
   require(d.get('settled') is True and d.get('no_dispute') is True and d.get('backup_confirmed') is True,'Reconfirm payment, dispute status and backup availability')
   if j['brand']=='BMS':require(d.get('winner_revoked') is True,'Confirm previous provider was released and will not perform the job')
   ref=clean(d,'reference');candidates=c.execute("SELECT * FROM job_offers WHERE job_id=? AND status='backup' ORDER BY responded_at,id",(id,)).fetchall()
   backup=next((o for o in candidates if eligible(read(c,'providers',o['provider_id']),j,c)),None)
   require(backup is not None,'No eligible standby; escalate to dispatch')
   require(d.get('provider_id')==backup['provider_id'],'Select and reconfirm the first eligible standby')
   c.execute("UPDATE job_offers SET status='withdrawn' WHERE job_id=? AND status='winner'",(id,))
   c.execute("UPDATE job_offers SET status='winner' WHERE id=?",(backup['id'],))
   c.execute("UPDATE jobs SET provider_id=? WHERE id=?",(backup['provider_id'],id));audit(c,id,'reassigned:'+ref,actor);return {'status':'assigned'}
  elif action=='offer':
   require(st=='paid','Payment must be verified');p=read(c,'providers',clean(d,'provider_id'));require(p['status']=='active' and p['expiry']>=date.today().isoformat(),'Provider not eligible')
   require(all(p[k]==j[k] for k in ('brand','service','state','zip')),'Provider coverage mismatch');require(j['cost']==p['rate'] and p['available']==1,'Agreed provider rate or availability mismatch')
   c.execute("UPDATE jobs SET provider_id=?,status='offered' WHERE id=?",(p['id'],id))
  elif action=='start':
   require(st=='assigned','Provider must accept first');p=read(c,'providers',j['provider_id']);require(eligible(p,j,c) if j['brand']=='BMS' else p['status']=='active' and p['expiry']>=date.today().isoformat(),'Provider no longer eligible');c.execute("UPDATE jobs SET status='in_progress' WHERE id=?",(id,));c.execute("UPDATE job_offers SET status='closed' WHERE job_id=? AND status IN ('pending','backup')",(id,))
  elif action=='complete':
   require(st=='in_progress','Job must start first');require(d.get('verified') is True,'Completion evidence required');c.execute("UPDATE jobs SET qa_ref=?,status='qa_complete' WHERE id=?",(clean(d,'reference'),id))
  elif action=='approve_payout':
   require(st=='qa_complete','Verified completion required');require(d.get('owner_approved') is True and d.get('no_dispute') is True and d.get('settled') is True,'Owner approval, available funds and dispute check required');financial(c,j,'payout_approved',clean(d,'reference'),j['cost'],actor);c.execute("UPDATE jobs SET approval_ref=?,status='payout_approved' WHERE id=?",(clean(d,'reference'),id))
  elif action=='record_payout':
   require(st=='payout_approved','Owner must approve first');require(d.get('brand')==j['brand'] and cents(d,'amount')==j['cost'] and d.get('actual_remittance') is True and d.get('no_dispute') is True and d.get('settled') is True,'Actual remittance, brand, amount, available funds and dispute check required');financial(c,j,'payout_recorded',clean(d,'reference'),j['cost'],actor);c.execute("UPDATE jobs SET payout_ref=?,status='reconciled' WHERE id=?",(clean(d,'reference'),id))
  elif action=='cancel':
   require(st in ('request','quoted'),'Paid jobs require separate refund/dispute handling; escalate');c.execute("UPDATE jobs SET status='cancelled' WHERE id=?",(id,))
  audit(c,id,action,actor);return {'status':read(c,'jobs',id)['status']}
 raise Problem('Unknown action')

class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def actor(self,c,brand=None):
  auth=self.headers.get('Authorization','')
  if not auth.startswith('Bearer '):return 'public'
  peer=self.client_address[0]
  if auth_limited(peer):return 'public'
  t=auth[7:]
  if len(t)>256:auth_failed(peer);return 'public'
  if brand=='BMS' and t.startswith('bms1_'):
   a=bms_auth.authenticate(c,t)
   if a:
    c.bms_account_id=a['id'];return a['provider_id'] if a['role']=='provider' else a['role']
   auth_failed(peer);return 'public'
  if ADMIN and hmac.compare_digest(t,ADMIN):return 'public' if brand=='BMS' and bms_auth.enforced(c) else 'staff'
  if OWNER and hmac.compare_digest(t,OWNER):return 'public' if brand=='BMS' and bms_auth.enforced(c) else 'owner'
  p=c.execute("SELECT id FROM providers WHERE token_hash=? AND status IN ('active','approved') AND token_expires>? AND expiry>=date('now')",(tokenhash(t),int(time.time()))).fetchone()
  if p:
   if bms_auth.configured(c) and read(c,'providers',p['id'])['brand']=='BMS':return 'public'
   return p['id']
  auth_failed(peer);return 'public'
 def send(self,status,body,ctype='application/json'):
  if isinstance(body,dict):body=json.dumps(body)
  if isinstance(body,str):body=body.encode()
  self.send_response(status);self.send_header('Content-Type',ctype if ctype.startswith('image/') else ctype+'; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");self.end_headers();self.wfile.write(body)
 def do_GET(self):
  brand,path=scoped_path(urlparse(self.path).path)
  if brand and path in ('/','/workspace','/provider','/enroll','/request'):return self.send(200,brand_page(path,brand),'text/html')
  if path in ('/','/workspace','/provider','/enroll','/app.js','/style.css'):
   f={'/':'welcome.html','/workspace':'index.html','/provider':'index.html','/enroll':'index.html','/app.js':'app.js','/style.css':'style.css'}[path];return self.send(200,(BASE/f).read_text(),{'/app.js':'text/javascript','/style.css':'text/css'}.get(path,'text/html'))
  if path in ('/bms-logo.jpg','/qnp-logo.jpg'):
   return self.send(200,base64.b64decode((BASE/(path[1:-4]+'.b64')).read_text()),'image/jpeg')
  if path=='/health':return self.send(200,{'status':'ok','mode':MODE,'snapshot_restore_check':BACKUP_STATUS})
  if path=='/api/options':
   with db() as c:
    return self.send(200,{'services':({brand:SERVICES[brand]} if brand else SERVICES),'states':sorted(STATES),'mode':MODE,'bms_public_intake':bms_network.enabled(MODE),'bms_public_enrollment':bms_network.enrollment_enabled(MODE),'bms_handbook_version':bms_network.HANDBOOK_VERSION,**({'bms_mfa_setup':bms_auth.configured(c),'bms_mfa_enforced':bms_auth.enforced(c)} if brand=='BMS' else {})})
  with db() as c:
   actor=scoped_actor(c,self.actor(c,brand),brand)
   # Legacy unscoped dashboard must not expose protected BMS objects.
   if brand is None and bms_auth.configured(c):brand='QNP'
   if path=='/api/staff' and actor in ('staff','owner'):
    providers=[public_provider(dict(x)) for x in c.execute('SELECT * FROM providers WHERE (? IS NULL OR brand=?)',(brand,brand))]
    if brand=='BMS' and bms_auth.configured(c):
     for p in providers:p['mfa_ready']=bms_auth.provider_ready(c,p['id'])
    jobs=[dict(x) for x in c.execute('SELECT * FROM jobs WHERE (? IS NULL OR brand=?)',(brand,brand))]
    ids={x['id'] for x in providers+jobs};jobids={x['id'] for x in jobs}
    return self.send(200,{'role':actor,'brand':brand,**({'individual_account':getattr(c,'bms_account_id',None),'mfa_enforced':bms_auth.enforced(c),'accounts':[dict(x) for x in c.execute('SELECT identifier,name,role,enabled FROM bms_accounts ORDER BY role,identifier')] if actor=='owner' and getattr(c,'bms_account_id',None) else []} if brand=='BMS' else {}),'providers':providers,'jobs':jobs,'job_offers':[dict(x) for x in c.execute('SELECT * FROM job_offers ORDER BY responded_at,id') if x['job_id'] in jobids],'financial_events':[dict(x) for x in c.execute('SELECT * FROM financial_events WHERE (? IS NULL OR brand=?) ORDER BY id DESC LIMIT 100',(brand,brand))],'audit':[dict(x) for x in c.execute('SELECT * FROM audit ORDER BY id DESC') if not brand or x['entity'] in ids][:100],'integrations':integrations.summary(c,brand),**({'enrollment_review':[dict(id=x['id'],created_at=x['created_at'],**json.loads(x['payload'])) for x in c.execute('SELECT id,created_at,payload FROM bms_enrollment_review ORDER BY created_at,id LIMIT 1000')]} if brand=='BMS' and actor=='owner' else {}),**({'customer_review':[dict(id=x['id'],created_at=x['created_at'],**json.loads(x['payload'])) for x in c.execute('SELECT id,created_at,payload FROM bms_customer_review ORDER BY created_at,id LIMIT 1000')]} if brand=='BMS' and actor=='owner' else {})})
   if path=='/api/provider' and actor.startswith('PR-'):
    p=public_provider(read(c,'providers',actor))
    if p['brand']=='BMS':
     for k in ('approved_ref','verification_ref','verification_source','application_notes'):p.pop(k,None)
    return self.send(200,{'provider':p,'handbook':integrations.handbook(read(c,'providers',actor)['brand']),'offers':[dict(x) for x in c.execute("SELECT j.id,j.brand,j.service,j.state,j.zip,j.requested,j.cost,j.dispatch_scope,o.round_token AS offer_token,o.expires_at,CASE WHEN j.provider_id=? THEN j.status WHEN o.status='pending' THEN 'offered' ELSE 'backup' END AS status FROM jobs j LEFT JOIN job_offers o ON o.job_id=j.id AND o.provider_id=? WHERE (j.provider_id=? AND j.status IN ('offered','assigned','in_progress')) OR (o.status IN ('pending','backup') AND j.status IN ('offered','assigned') AND (o.status='backup' OR o.expires_at IS NULL OR o.expires_at>strftime('%s','now')))",(actor,actor,actor))]})
  self.send(403,{'error':'Access denied'})
 def do_POST(self):
  try:
   require(self.headers.get('Content-Type','').split(';')[0]=='application/json','JSON required')
   origin=self.headers.get('Origin')
   if origin:require(urlparse(origin).netloc==self.headers.get('Host') and (MODE=='sandbox' or origin.startswith('https://')),'Cross-origin request denied')
   n=int(self.headers.get('Content-Length','0'));require(0<n<=8192,'Invalid request size');d=json.loads(self.rfile.read(n));require(isinstance(d,dict),'Object required')
   with db() as c:
    c.execute('BEGIN IMMEDIATE');bms_network.sweep(c,int(time.time()),audit);bms_auth.prune(c)
   with db() as c:
    c.execute('BEGIN IMMEDIATE');brand,path=scoped_path(urlparse(self.path).path)
    if path.startswith('/api/auth/'):
     require(brand=='BMS','Dedicated BMS authorization route required')
     auth=self.headers.get('Authorization','');token=auth[7:] if auth.startswith('Bearer ') else ''
     try:
      result=bms_auth.handle(c,DB,path,d,self.client_address[0],token,OWNER);status=200
     except bms_auth.AuthError as e:
      # Rate limit counters persist even when authentication is denied.
      result={'error':str(e)};status=400
    else:
     actor=scoped_actor(c,self.actor(c,brand),brand);guard_brand(c,brand,path,d,actor);result=route(c,path,d,actor);status=200
   self.send(status,result)
  except (Problem,ValueError,sqlite3.IntegrityError) as e:self.send(400,{'error':str(e) if isinstance(e,Problem) else 'Invalid or duplicate data'})
  except Exception:self.send(500,{'error':'Server error'})
if __name__=='__main__':
 require(MODE in ('sandbox','pilot'),'Explicit sandbox or closed pilot mode required')
 require(len(ADMIN)>=32 and len(OWNER)>=32 and ADMIN!=OWNER,'Separate random staff and owner secrets of at least 32 characters required')
 require(all(re.fullmatch('acct_[A-Za-z0-9]+',v) for v in MERCHANTS.values()) and MERCHANTS['BMS']!=MERCHANTS['QNP'],'Distinct approved brand merchant accounts required')
 if MODE=='pilot':
  require(os.path.isabs(DB) and DB.startswith('/var/data/'),'Pilot requires a separate persistent disk database under /var/data')
  require(os.environ.get('OPS_PILOT_APPROVED')=='yes','Closed pilot deployment must be explicitly approved')
  require(os.environ.get('OPS_EXTERNAL_TLS')=='yes','Pilot requires HTTPS at the hosting edge')
 os.umask(0o077)
 init()
 if MODE=='pilot':
  try:backup_verify();print('Startup snapshot restore-check verified',flush=True)
  except Exception:print('Snapshot verification failed; review disk and backup status',flush=True)
  threading.Thread(target=backup_daemon,daemon=True).start()
  threading.Thread(target=dispatch_deadline_daemon,daemon=True).start()
  threading.Thread(target=integrations.worker,args=(db,MODE),daemon=True).start()
 ThreadingHTTPServer(('0.0.0.0' if MODE=='pilot' else '127.0.0.1',int(os.environ.get('PORT','8080'))),Handler).serve_forever()
