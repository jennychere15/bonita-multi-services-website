"""Durable, explicitly enabled Close CRM bridge. No payment API and no automatic qualification."""
import base64, hashlib, json, os, re, sqlite3, time
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from datetime import date

URL='https://bms-qnp-operations-portal-1tx6.onrender.com'
# Account-specific mappings are supplied only in the private host environment.
try:RUNTIME=json.loads(os.environ.get('OPS_CLOSE_RUNTIME_CONFIG','{}'))
except (ValueError,TypeError):RUNTIME={}
if not isinstance(RUNTIME,dict):RUNTIME={}
def mapping(name,keys):
 return RUNTIME.get(name) or {k:'test_'+name+'_'+k for k in keys.split()}
SENDER=RUNTIME.get('sender',{'BMS':'bms@example.invalid','QNP':'qnp@example.invalid'})
BRANDS={'BMS':'Bonita Multi-Services LLC','QNP':'Quick Notary Public LLC'}
LEAD_FIELDS=mapping('lead_fields','external expiry availability stage service coverage credential')
OPP_FIELDS=mapping('opp_fields','ref brand service coverage credential cost qa payment provider payout')
PSTAGES=mapping('p_stages','applied active suspended')
JSTAGES=mapping('j_stages','request quoted paid offered assigned in_progress qa_complete payout_approved reconciled cancelled')
RUNTIME_READY=all(RUNTIME.get(x) for x in ('sender','lead_fields','opp_fields','p_stages','j_stages','authorized_user'))
class Review(Exception): pass
class Retry(Exception): pass
class NoRedirect(HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs):return None
def config():
 return {'crm':RUNTIME_READY and bool(os.environ.get('OPS_CLOSE_API_KEY')) and os.environ.get('OPS_CLOSE_SYNC')=='yes','email':os.environ.get('OPS_CLOSE_EMAIL')=='yes','sms':False}
def init(c):
 c.executescript("""
 CREATE TABLE IF NOT EXISTS integration_events(id INTEGER PRIMARY KEY,event_key TEXT UNIQUE,kind TEXT NOT NULL,entity TEXT NOT NULL,recipient TEXT,job TEXT,state TEXT DEFAULT 'queued',attempts INTEGER DEFAULT 0,not_before INTEGER DEFAULT 0,remote_id TEXT,reason TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
 CREATE TABLE IF NOT EXISTS close_links(entity TEXT PRIMARY KEY,lead_id TEXT NOT NULL,opportunity_id TEXT);
 """)
 # Existing real records are only backfilled to CRM; no historical mail is triggered.
 for entity in c.execute("SELECT id FROM providers UNION ALL SELECT id FROM jobs").fetchall():
  queue(c,'sync',entity[0],key='initial:'+entity[0])
 # If the process stopped during a request, the remote result is ambiguous.
 c.execute("UPDATE integration_events SET state='review',reason='Interrupted during processing; reconcile remote record before retry' WHERE state='processing'")
def queue(c,kind,entity,recipient=None,job=None,key=None):
 c.execute('INSERT OR IGNORE INTO integration_events(event_key,kind,entity,recipient,job) VALUES(?,?,?,?,?)',(key or ':'.join([kind,entity,recipient or '',job or '']),kind,entity,recipient,job))
def event(c,entity,action,actor,audit_id):
 p=c.execute('SELECT * FROM providers WHERE id=?',(entity,)).fetchone()
 j=c.execute('SELECT * FROM jobs WHERE id=?',(entity,)).fetchone()
 if p:
  if action in ('applied','applied_unverified','approved','suspended','availability_updated','credential_reviewed','handbook_acknowledged'):
   queue(c,'sync',entity,key=f'audit:{audit_id}:sync')
  if action in ('applied','applied_unverified'):
   queue(c,'application',entity,entity,key='application:'+entity)
  if action=='approved':queue(c,'welcome',entity,entity,key='welcome:'+entity)
 if j:
  queue(c,'sync',entity,key=f'audit:{audit_id}:sync')
  if action=='broadcast':
   for o in c.execute("SELECT provider_id FROM job_offers WHERE job_id=? AND status='pending'",(entity,)).fetchall():
    queue(c,'offer',entity,o[0],entity,key=f'offer:{audit_id}:{o[0]}')
  elif action=='offer' and j['provider_id']:queue(c,'offer',entity,j['provider_id'],entity,key=f'offer:{audit_id}:{j["provider_id"]}')
  elif action in ('broadcast_winner','accept') and j['provider_id']:queue(c,'winner',entity,j['provider_id'],entity,key=f'winner:{audit_id}')
  elif action=='broadcast_backup':queue(c,'backup',entity,actor,entity,key=f'backup:{audit_id}')
  elif action.startswith('reassigned:') and j['provider_id']:queue(c,'winner',entity,j['provider_id'],entity,key=f'winner:{audit_id}')
def api(method,path,payload=None,mutating=False):
 key=os.environ.get('OPS_CLOSE_API_KEY')
 if not key:raise Retry('Close authorization not configured')
 req=Request('https://api.close.com/api/v1/'+path.lstrip('/'),data=json.dumps(payload).encode() if payload is not None else None,headers={'Authorization':'Basic '+base64.b64encode((key+':').encode()).decode(),'Content-Type':'application/json','Accept':'application/json'},method=method)
 try:
  with build_opener(NoRedirect()).open(req,timeout=15) as resp:return json.load(resp)
 except HTTPError as e:
  if e.code==429:raise Retry('Close rate limit; retry later')
  if e.code in (401,403):raise Retry('Close authentication/permission needs review')
  if e.code>=500 and not mutating:raise Retry('Close temporarily unavailable')
  raise Review('Close rejected request or outcome uncertain; HTTP '+str(e.code))
 except (URLError,TimeoutError,OSError,ValueError):raise Review('Uncertain remote write; reconcile before retry') if mutating else Retry('Close connection unavailable')
def search_contacts(email,call=api):
 query={'type':'and','queries':[{'type':'object_type','object_type':'contact'},{'type':'text','value':email}]}
 cursor=None;matches=[]
 for _ in range(10):
  data={'query':query,'_fields':{'contact':['id','lead_id','emails']}}
  if cursor:data['cursor']=cursor
  r=call('POST','data/search/',data)
  for c in r.get('data',[]):
   if any(str(e.get('email','')).lower()==email.lower() for e in c.get('emails',[])):matches.append(c)
  cursor=r.get('cursor')
  if not cursor:return matches
 raise Review('Contact search is incomplete; no blind create')
def cf(fields,values):return {'custom.'+fields[k]:v for k,v in values.items() if v is not None}
def refval(record,field):return record.get('custom.'+field,record.get('custom',{}).get(field))
def sync(c,entity,call=api):
 row=c.execute('SELECT * FROM providers WHERE id=?',(entity,)).fetchone();isprovider=bool(row)
 row=row or c.execute('SELECT * FROM jobs WHERE id=?',(entity,)).fetchone()
 if row is None:raise Review('Record missing')
 r=dict(row);leadname=r['company'] if isprovider else r['contact']
 link=c.execute('SELECT * FROM close_links WHERE entity=?',(entity,)).fetchone()
 if link:
  lead_id=link['lead_id']
 else:
  matches=search_contacts(r['email'],call)
  ids={m['lead_id'] for m in matches}
  if len(ids)>1:raise Review('Multiple Close leads have exact contact email')
  if ids:lead_id=next(iter(ids))
  else:
   created=call('POST','lead/',{'name':leadname,'contacts':[{'name':leadname,'emails':[{'email':r['email'],'type':'office'}],**({'phones':[{'phone':r['business_phone'],'type':'office'}]} if isprovider and r.get('business_phone') else {})}]},True);lead_id=created.get('id')
   if not lead_id:raise Review('Create outcome lacks lead ID')
  c.execute('INSERT OR IGNORE INTO close_links(entity,lead_id) VALUES(?,?)',(entity,lead_id));c.commit()
 lead=call('GET','lead/'+lead_id+'/?_fields=id,contacts,opportunities,custom')
 if not any(str(e.get('email','')).lower()==r['email'].lower() for contact in lead.get('contacts',[]) for e in contact.get('emails',[])):raise Review('Linked lead contact no longer matches')
 old=[o for o in lead.get('opportunities',[]) if refval(o,OPP_FIELDS['ref'])==entity]
 if len(old)>1:raise Review('Duplicate portal reference in Close')
 if link and link['opportunity_id'] and (not old or old[0]['id']!=link['opportunity_id']):raise Review('Linked opportunity reference changed')
 vals={'ref':entity,'brand':r['brand'],'service':r['service'],'coverage':r['state']+' '+r['zip']}
 if isprovider:
  stage=r['status'];current=stage=='active' and r.get('expiry','')>=date.today().isoformat()
  status=PSTAGES['active'] if current else PSTAGES['applied'] if stage=='applied' else PSTAGES['suspended']
  vals['credential']='Verified' if current else 'Not reviewed' if stage=='applied' else 'Expired / blocked'
  # Aggregate only same email's portal rows; declared coverage is labeled as such.
  rows=[dict(x) for x in c.execute('SELECT * FROM providers WHERE email=?',(r['email'],))]
  valid=[x for x in rows if x['status']=='active' and x['expiry'] and x['expiry']>=date.today().isoformat()]
  leadpatch=cf(LEAD_FIELDS,{'external':'; '.join(x['id'] for x in rows),'service':'; '.join(sorted({x['brand']+' '+x['service'] for x in valid})) or 'None verified','coverage':'; '.join(sorted({x['state']+' '+x['zip'] for x in valid})) or 'None verified','stage':'Active' if valid else 'Verification pending' if any(x['status']=='applied' for x in rows) else 'Suspended','availability':'Available' if any(x['available'] for x in valid) else 'Paused' if valid else 'Unknown','expiry':min((x['expiry'] for x in valid),default=None),'credential':'; '.join((x['id']+' verified '+x['expiry']+' '+(x.get('verification_source') or 'review source pending')+' '+(x.get('verified_at') or '')) if x in valid else (x['id']+' unverified: '+(x.get('credential_type') or 'not declared')+' '+(x.get('credential_authority') or '')+' '+(x.get('declared_expiry') or '')) for x in rows)})
  # Never overwrite preexisting unrelated portal metadata.
  prev=refval(lead,LEAD_FIELDS['external'])
  if prev and not set(str(prev).split('; ')).issubset({x['id'] for x in rows}):raise Review('Existing portal ID differs; reconcile CRM record')
  call('PUT','lead/'+lead_id+'/',leadpatch,True)
 else:
  status=JSTAGES.get(r['status'])
  if not status:raise Review('Held job: preserve Close stage and review dispute')
  vals.update(cost=r['cost']/100 if r['cost'] is not None else None,provider=r['provider_id'],payment='Verified paid' if r['payment_ref'] else 'Awaiting payment' if r['quote'] else 'Not quoted',qa='Verified completed' if r['qa_ref'] else 'Pending',payout='Paid / reconciled' if r['payout_ref'] else 'Approved' if r['approval_ref'] else 'Pending owner approval' if r['qa_ref'] else 'Not due')
 patch=cf(OPP_FIELDS,vals);patch['status_id']=status
 if old:opp_id=old[0]['id'];call('PUT','opportunity/'+opp_id+'/',patch,True)
 else:
  # Existing same-category opportunities without a portal reference may be a duplicate.
  if any(not refval(o,OPP_FIELDS['ref']) and o.get('status_id') in set(PSTAGES.values())|set(JSTAGES.values()) and (not refval(o,OPP_FIELDS['service']) or refval(o,OPP_FIELDS['service'])==r['service']) for o in lead.get('opportunities',[])):raise Review('Existing unlinked opportunity may duplicate this record')
  patch['lead_id']=lead_id;patch['note']='Portal reference '+entity+' | '+r['brand']+' | '+r['service']
  created=call('POST','opportunity/',patch,True);opp_id=created.get('id')
  if not opp_id:raise Review('Opportunity create outcome lacks ID')
 c.execute('UPDATE close_links SET opportunity_id=? WHERE entity=?',(opp_id,entity));c.commit()
 return opp_id
HANDBOOK="""Provider welcome guide
Our mission: dependable, responsive coordination with integrity, confidentiality, local expertise and accountability.
Accept only assignments you are qualified and available to perform. First eligible acceptance wins; standby is not an assignment. Do not travel or contact customers until confirmed.
Confirm scope, arrival time, authorized deliverables and compensation. Perform only authorized services within your professional qualifications and jurisdiction. Protect customer information and use secure delivery. Report completion and problems immediately.
Notify dispatch immediately if unable to fulfill. Do not transfer jobs yourself or incur extra costs without approval. No new cancellation charge is established by this guide; any lawful charge must be disclosed in the job-specific agreement.
Payment follows applicable agreements, verified completion and owner review. No minimum workload or earnings are guaranteed. Providers may decline work and are not exclusive. This guide is not a contract or legal classification determination.
Report credential expiry and business changes immediately. Never send personal identity documents, bank details, passwords or tax forms by ordinary email. Use approved secure channels.
"""
def handbook(brand):
 supplement={'BMS':'Perform only agreed business or field services. Avoid unlicensed professional advice, preserve confidential client material, and confirm the written scope and proof of delivery.',
 'QNP':'Perform notarial acts only under an active commission and applicable state law. Confirm identity and signer willingness independently; do not give legal advice or promise acceptance of an apostille. Use approved secure document handling.'}
 return BRANDS[brand]+' | '+HANDBOOK+'\nService-specific expectations: '+supplement[brand]
def notification(c,e,call=api):
 p=c.execute('SELECT * FROM providers WHERE id=?',(e['recipient'],)).fetchone()
 if not p:raise Review('Provider missing')
 p=dict(p);kind=e['kind']
 if kind=='application':
  if p['status']!='applied':return 'obsolete'
  if c.execute("SELECT 1 FROM integration_events e JOIN providers p ON p.id=e.recipient WHERE e.kind='application' AND e.id<>? AND e.state IN ('submitted','sent') AND p.email=? AND p.brand=? AND e.created_at>=datetime('now','-1 day')",(e['id'],p['email'],p['brand'])).fetchone():return 'obsolete'
  subject='Application received'
  body='Thank you for applying. We will review your business qualifications and coverage. No approval or assignment is guaranteed. Do not send sensitive identity, tax or payment data by email.'
 elif kind=='welcome':
  if p['status']!='active' or p['expiry']<date.today().isoformat():return 'obsolete'
  subject='Welcome to our qualified service network'
  body='Welcome. Your approved service is '+p['service']+' in '+p['state']+' '+p['zip']+'. Sign in using the separate securely delivered access code: '+URL+'/'+p['brand'].lower()+'/provider\n\n'+handbook(p['brand'])
 else:
  j=c.execute('SELECT * FROM jobs WHERE id=?',(e['job'],)).fetchone()
  if not j or j['status'] not in ('offered','assigned'):return 'obsolete'
  o=c.execute('SELECT status FROM job_offers WHERE job_id=? AND provider_id=?',(e['job'],p['id'])).fetchone()
  if p['status']!='active' or not p['available'] or p['expiry']<date.today().isoformat():return 'obsolete'
  if kind=='offer' and not ((o and o['status']=='pending') or (not o and j['provider_id']==p['id'] and j['status']=='offered')):return 'obsolete'
  if kind=='winner' and j['provider_id']!=p['id']:return 'obsolete'
  if kind=='backup' and (not o or o['status']!='backup'):return 'obsolete'
  subject={'offer':'Service opportunity','winner':'Assignment confirmed','backup':'Standby recorded'}[kind]+' | '+j['id']
  body=({'offer':'Review and respond promptly. First eligible acceptance wins.','winner':'You are the confirmed provider. Contact dispatch securely for the detailed scope; do not travel until instructions are confirmed.','backup':'You are on standby only; do not travel or contact the customer.'}[kind])+f"\nService: {j['service']}\nArea: {j['state']} {j['zip']}\nRequested: {j['requested']}\nScope: {j['dispatch_scope'] or j['service']}\nAgreed compensation: ${j['cost']/100:.2f}\nWorkspace: {URL}/{p['brand'].lower()}/provider"
 # No customer name, contact, original free-text scope, credentials, or login token in emails.
 link=c.execute('SELECT lead_id FROM close_links WHERE entity=?',(p['id'],)).fetchone()
 if not link or not c.execute('SELECT opportunity_id FROM close_links WHERE entity=? AND opportunity_id IS NOT NULL',(p['id'],)).fetchone():raise Retry('Waiting for complete provider CRM sync')
 sender=SENDER[p['brand']];account=os.environ.get('OPS_CLOSE_'+p['brand']+'_EMAIL_ACCOUNT_ID','')
 if not account:
  accounts=call('GET','connected_account/').get('data',[])
  candidates=[a['id'] for a in accounts if re.fullmatch('emailacct_[A-Za-z0-9]+',a.get('id','')) and any(str(x.get('email','')).lower()==sender for x in a.get('identities',[]))]
  if len(set(candidates))!=1:raise Retry('Exact brand sender is not uniquely connected in Close')
  account=candidates[0]
 if not re.fullmatch('emailacct_[A-Za-z0-9]+',account):raise Retry('Invalid brand email account ID')
 payload={'lead_id':link['lead_id'],'status':'outbox','sender':sender,'email_account_id':account,'to':[p['email']],'subject':subject+' ['+str(e['id'])+']','body_text':body+'\n\nProvider Relations Team | '+BRANDS[p['brand']]}
 response=call('POST','activity/email/',payload,True)
 if not response.get('id'):raise Review('Email delivery submission result unclear')
 return response['id']
def process_one(connect,mode,call=api,force=False):
 conf=config()
 if mode!='pilot' and not force:return False
 if not conf['crm'] and not force:return False
 with connect() as c:
  c.execute('BEGIN IMMEDIATE')
  row=c.execute("SELECT * FROM integration_events e WHERE state='queued' AND not_before<=? AND (kind='sync' OR ?) AND NOT EXISTS (SELECT 1 FROM integration_events b WHERE b.entity=e.entity AND b.kind='sync' AND b.state='review') ORDER BY CASE WHEN kind='sync' THEN 0 ELSE 1 END,id LIMIT 1",(int(time.time()),int(conf['email'] or force))).fetchone()
  if not row:
   submitted=c.execute("SELECT * FROM integration_events WHERE state='submitted' AND not_before<=? ORDER BY id LIMIT 1",(int(time.time()),)).fetchone()
   if not submitted:return False
   e=dict(submitted);c.execute("UPDATE integration_events SET not_before=? WHERE id=?",(int(time.time())+60,e['id']));c.commit()
   try:
    status=call('GET','activity/email/'+e['remote_id']+'/').get('status')
    if status=='sent':c.execute("UPDATE integration_events SET state='sent' WHERE id=?",(e['id'],))
    elif status=='error':c.execute("UPDATE integration_events SET state='review',reason='Close reports email delivery error' WHERE id=?",(e['id'],))
   except Exception:pass
   return True
  e=dict(row);c.execute("UPDATE integration_events SET state='processing',attempts=attempts+1 WHERE id=?",(e['id'],))
 with connect() as c:
  try:
   result=sync(c,e['entity'],call) if e['kind']=='sync' else notification(c,e,call)
   state='skipped' if result=='obsolete' else 'synced' if e['kind']=='sync' else 'submitted'
   c.execute('UPDATE integration_events SET state=?,remote_id=?,reason=NULL WHERE id=?',(state,result,e['id']))
  except Retry as exc:
   c.execute("UPDATE integration_events SET state=?,not_before=?,reason=? WHERE id=?",('review' if e['attempts']>=7 else 'queued',int(time.time())+min(3600,30*2**e['attempts']),str(exc),e['id']))
  except Exception as exc:
   c.execute("UPDATE integration_events SET state='review',reason=? WHERE id=?",(str(exc) if isinstance(exc,Review) else 'Unexpected integration error; reconcile before retry',e['id']))
 return True
AUTH_STATUS='not_checked'
def preflight(call=api):
 me=call('GET','me/')
 if not RUNTIME_READY or me.get('id')!=RUNTIME['authorized_user']:raise Review('Close key does not belong to the authorized BMS account')
 fields=call('GET','custom_field/lead/').get('data',[])
 if not set(LEAD_FIELDS.values()).issubset({f.get('id') for f in fields}):raise Review('Close key is not scoped to the expected organization')
def worker(connect,mode):
 global AUTH_STATUS
 checked=0
 while True:
  try:
   if not config()['crm']:AUTH_STATUS='disabled';time.sleep(5);continue
   if time.time()-checked>300:
    preflight();AUTH_STATUS='verified';checked=time.time()
   if not process_one(connect,mode):time.sleep(3)
  except Exception:AUTH_STATUS='authorization_or_connection_review';checked=0;time.sleep(30)
def summary(c,brand=None):
 where=' WHERE (? IS NULL OR entity IN (SELECT id FROM providers WHERE brand=? UNION SELECT id FROM jobs WHERE brand=?))'
 args=(brand,brand,brand)
 return {'configured':config(),'authorization':AUTH_STATUS,'counts':{r[0]:r[1] for r in c.execute('SELECT state,COUNT(*) FROM integration_events'+where+' GROUP BY state',args)},'recent':[dict(r) for r in c.execute('SELECT id,kind,entity,state,attempts,reason,remote_id FROM integration_events'+where+' ORDER BY id DESC LIMIT 100',args)]}
