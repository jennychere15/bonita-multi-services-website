import unittest,tempfile,os,sys,threading,json,urllib.request,urllib.error
from pathlib import Path
import server
from datetime import date,timedelta
class Flow(unittest.TestCase):
 def setUp(self):
  # Build tests must never inherit the real deployment's MFA configuration.
  saved={k:os.environ.pop(k,None) for k in ('OPS_BMS_MFA_SETUP','OPS_BMS_OWNER_EMAIL')}
  def restore():
   for k,v in saved.items():
    if v is None:os.environ.pop(k,None)
    else:os.environ[k]=v
  self.addCleanup(restore)
  self.tmp=tempfile.TemporaryDirectory();server.DB=str(Path(self.tmp.name)/'test.sqlite3');server.ADMIN='test-only-'+('x'*32);server.OWNER='owner-test-'+('y'*32);server.MODE='sandbox';server.MERCHANTS={'BMS':'acct_testBMS','QNP':'acct_testQNP'};server.init()
  self.http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler);self.thread=threading.Thread(target=self.http.serve_forever,daemon=True);self.thread.start();self.base='http://127.0.0.1:'+str(self.http.server_port)
 def tearDown(self):self.http.shutdown();self.http.server_close();self.tmp.cleanup()
 def req(self,path,data=None,token=None,expected=200):
  h={'Content-Type':'application/json'}
  if token:h['Authorization']='Bearer '+token
  r=urllib.request.Request(self.base+path,headers=h,data=json.dumps(data).encode() if data is not None else None)
  try:
   with urllib.request.urlopen(r) as x:code=x.status;body=json.load(x)
  except urllib.error.HTTPError as e:
   with e:code=e.code;body=json.load(e)
  self.assertEqual(code,expected,body);return body
 def test_end_to_end(self):
  base=dict(brand='QNP',service='Mobile notary',state='TN',zip='37201',consent=True)
  p=self.req('/api/apply',dict(base,company='Fictional Provider',email='provider@example.invalid'))['id']
  self.assertNotIn('id',self.req('/api/apply',dict(base,company='Fictional Provider',email='provider@example.invalid')))
  j=self.req('/api/request',dict(base,contact='Fictional Customer',email='customer@example.invalid',requested='2030-01-03 ET',scope='Fictional appointment'))['id']
  self.req('/api/staff',expected=403)
  self.req('/api/provider/approve',dict(id=p),server.ADMIN,400)
  approve=dict(id=p,credentials=True,agreement=True,insurance=True,payout_ready=True,owner_approved=True,expiry=(date.today()+timedelta(days=365)).isoformat(),reference='fictional-review',rate=10000)
  self.req('/api/provider/approve',approve,server.ADMIN,400)
  t=self.req('/api/provider/approve',approve,server.OWNER)['provider_token']
  def action(a,expected=200,auth=None,**v):return self.req('/api/job',dict(id=j,action=a,**v),auth or server.ADMIN,expected)
  action('offer',400,provider_id=p)
  action('quote',400,quote=8000,cost=10000,fees=1000,customer_agreed=True,lawful_scope=True)
  action('quote',quote=25000,cost=10000,fees=1000,customer_agreed=True,lawful_scope=True)
  action('verify_payment',400,reference='fictional-payment',amount=25000,brand='BMS',settled=True,no_dispute=True,merchant_account='acct_testBMS')
  action('verify_payment',reference='fictional-payment',amount=25000,brand='QNP',settled=True,no_dispute=True,merchant_account='acct_testQNP')
  action('offer',provider_id=p)
  offer=self.req('/api/provider',token=t)['offers'][0];self.assertNotIn('email',offer);self.assertNotIn('contact',offer)
  self.req('/api/provider/respond',dict(id=j,action='decline'),t)
  action('start',400);action('offer',provider_id=p)
  self.req('/api/provider/respond',dict(id=j,action='accept'),t);action('start')
  action('approve_payout',400,auth=server.OWNER,reference='fictional-owner',owner_approved=True,no_dispute=True,settled=True)
  action('complete',reference='fictional-qa',verified=True)
  action('approve_payout',400,reference='fictional-owner',owner_approved=True,no_dispute=True,settled=True)
  action('approve_payout',auth=server.OWNER,reference='fictional-owner',owner_approved=True,no_dispute=True,settled=True)
  action('hold',reference='fictional-dispute')
  action('record_payout',400,auth=server.OWNER,reference='fictional-payout',amount=10000,brand='QNP',actual_remittance=True,no_dispute=True,settled=True)
  action('release_hold',auth=server.OWNER,reference='fictional-resolution',no_dispute=True,settled=True)
  action('approve_payout',auth=server.OWNER,reference='fictional-owner-second',owner_approved=True,no_dispute=True,settled=True)
  action('record_payout',400,auth=server.OWNER,reference='fictional-payout',amount=9999,brand='QNP',actual_remittance=True,no_dispute=True,settled=True)
  action('record_payout',auth=server.OWNER,reference='fictional-payout',amount=10000,brand='QNP',actual_remittance=True,no_dispute=True,settled=True)
  action('record_payout',400,auth=server.OWNER,reference='fictional-payout',amount=10000,brand='QNP',actual_remittance=True,no_dispute=True,settled=True)
  s=self.req('/api/staff',token=server.ADMIN);self.assertEqual(s['jobs'][0]['status'],'reconciled');self.assertNotIn('token_hash',s['providers'][0]);self.assertEqual(s['jobs'][0]['payment']-s['jobs'][0]['cost']-s['jobs'][0]['fees'],14000)
 def test_broadcast_first_accept_and_backup(self):
  from concurrent.futures import ThreadPoolExecutor
  base=dict(brand='QNP',service='Mobile notary',state='TN',zip='37201',consent=True)
  ids=[];tokens=[]
  for i in range(3):
   pid=self.req('/api/apply',dict(base,company='Fictional '+str(i),email=f'p{i}@example.invalid'))['id'];ids.append(pid)
   tokens.append(self.req('/api/provider/approve',dict(id=pid,credentials=True,agreement=True,insurance=True,payout_ready=True,owner_approved=True,expiry=(date.today()+timedelta(days=365)).isoformat(),reference='test-review',rate=10000),server.OWNER)['provider_token'])
  self.req('/api/provider/availability',{'available':False},tokens[2])
  jid=self.req('/api/request',dict(base,contact='Fictional Customer',email='customer@example.invalid',requested='2030-01-03 ET',scope='Fictional appointment'))['id']
  def act(action,**v):return self.req('/api/job',dict(id=jid,action=action,**v),server.ADMIN)
  act('quote',quote=20000,cost=10000,fees=1000,customer_agreed=True,lawful_scope=True)
  act('verify_payment',reference='fictional-broadcast-payment',amount=20000,brand='QNP',settled=True,no_dispute=True,merchant_account='acct_testQNP')
  self.assertEqual(act('broadcast')['offer_count'],2)
  self.assertEqual(self.req('/api/provider',token=tokens[2])['offers'],[])
  with ThreadPoolExecutor(max_workers=2) as ex:
   results=list(ex.map(lambda t:self.req('/api/provider/respond',dict(id=jid,action='accept'),t)['status'],tokens[:2]))
  self.assertCountEqual(results,['winner','backup'])
  roster=self.req('/api/staff',token=server.ADMIN);self.assertEqual(len([o for o in roster['job_offers'] if o['status']=='winner']),1)
  backup=ids[results.index('backup')]
  act('reassign',provider_id=backup,reference='withdrawal',settled=True,no_dispute=True,backup_confirmed=True)
  self.assertEqual(self.req('/api/staff',token=server.ADMIN)['jobs'][0]['provider_id'],backup)
  act('start')
 def test_integration_queue_and_idempotent_sync(self):
  import integrations
  from unittest.mock import patch
  base=dict(brand='QNP',service='Mobile notary',state='TN',zip='37201',consent=True,company='Fictional Provider',email='provider@example.invalid',credential_type='Notary commission',credential_authority='Fictional test authority',business_phone='555-010-0123')
  pid=self.req('/api/apply',base)['id']
  self.assertEqual(self.req('/api/staff',token=server.ADMIN)['integrations']['counts']['queued'],2)
  calls=[];lead={'id':'lead_fake','contacts':[{'emails':[{'email':base['email']}]}],'opportunities':[]}
  def fake(method,path,payload=None,mutating=False):
   calls.append((method,path,payload))
   if path=='data/search/':return {'data':[],'cursor':None}
   if method=='POST' and path=='lead/':return {'id':'lead_fake'}
   if method=='GET' and path.startswith('lead/'):return lead
   if method=='PUT' and path.startswith('lead/'):lead.update(payload);return lead
   if method=='POST' and path=='opportunity/':
    o={'id':'oppo_fake',**payload};lead['opportunities'].append(o);return o
   if method=='PUT' and path.startswith('opportunity/'):lead['opportunities'][0].update(payload);return lead['opportunities'][0]
   if method=='POST' and path=='activity/email/':return {'id':'acti_fake','status':'outbox'}
   if method=='GET' and path.startswith('activity/email/'):return {'status':'sent'}
   raise AssertionError((method,path))
  self.assertFalse(integrations.process_one(server.db,'sandbox',fake))
  self.assertTrue(integrations.process_one(server.db,'sandbox',fake,force=True))
  self.assertEqual(self.req('/api/staff',token=server.ADMIN)['integrations']['counts']['synced'],1)
  with patch.dict(os.environ,{'OPS_CLOSE_QNP_EMAIL_ACCOUNT_ID':'emailacct_mock'}):
   self.assertTrue(integrations.process_one(server.db,'sandbox',fake,force=True))
   self.assertTrue(integrations.process_one(server.db,'sandbox',fake,force=True))
  self.assertEqual(self.req('/api/staff',token=server.ADMIN)['integrations']['counts']['sent'],1)
  with server.db() as c:integrations.queue(c,'sync',pid,key='retry-test')
  integrations.process_one(server.db,'sandbox',fake,force=True)
  self.assertEqual(sum(1 for a,b,_ in calls if a=='POST' and b=='lead/'),1)
  self.assertEqual(sum(1 for a,b,_ in calls if a=='POST' and b=='opportunity/'),1)
  self.assertEqual(sum(1 for a,b,_ in calls if a=='POST' and b=='activity/email/'),1)
  self.assertTrue(any(a=='PUT' and b.startswith('opportunity/') for a,b,_ in calls))
 def test_credential_review_and_handbook(self):
  base=dict(brand='QNP',service='Mobile notary',state='TN',zip='37201',consent=True,company='Fictional Provider',email='provider@example.invalid',credential_type='Notary commission',credential_authority='Test agency')
  pid=self.req('/api/apply',base)['id']
  self.req('/api/provider/credential-review',dict(id=pid,source='https://example.invalid/registry',reference='Synthetic review',reviewed=True),expected=400)
  self.req('/api/provider/credential-review',dict(id=pid,source='https://example.invalid/registry',reference='Synthetic review',reviewed=True),server.ADMIN)
  data=dict(id=pid,credentials=True,agreement=True,insurance=True,payout_ready=True,owner_approved=True,expiry=(date.today()+timedelta(days=365)).isoformat(),reference='Synthetic review',rate=10000)
  t=self.req('/api/provider/approve',data,server.OWNER)['provider_token']
  self.assertIn('Provider welcome guide',self.req('/api/provider',token=t)['handbook'])
  self.req('/api/provider/handbook',{'acknowledged':True},t)
  self.assertTrue(self.req('/api/provider',token=t)['provider']['handbook_ack'])
  self.assertIn('welcome',[x['kind'] for x in self.req('/api/staff',token=server.ADMIN)['integrations']['recent']])
 def test_public_application(self):
  server.MODE='pilot'
  from unittest.mock import patch
  self.addCleanup(setattr,server,'MODE','sandbox')
  ctx=patch.dict(os.environ,{'OPS_BMS_PUBLIC_ENROLLMENT':'yes','OPS_BMS_PUBLIC_INTAKE':'no'});ctx.start();self.addCleanup(ctx.stop)
  base=dict(brand='BMS',service='Bookkeeping',state='IL',zip='60601',consent=True,company='Fictional',email='f@example.invalid',contact_name='Fictional Contact',business_phone='555-010-0123')
  r=self.req('/api/public-apply',base);self.assertNotIn('id',r)
  self.req('/api/public-apply',base)
  self.assertEqual(len(self.req('/api/staff',token=server.ADMIN)['providers']),0)
  self.assertEqual(len(self.req('/bms/api/staff',token=server.OWNER)['enrollment_review']),1)
  self.req('/api/public-apply',dict(base,credential='secret'),expected=400)
  self.req('/api/request',base,expected=400)
  server.MODE='sandbox'
 def test_branded_assets(self):
  for name in ('bms-logo','qnp-logo'):
   with urllib.request.urlopen(self.base+'/'+name+'.jpg') as r:
    self.assertEqual(r.headers.get_content_type(),'image/jpeg');self.assertTrue(r.read().startswith(b'\xff\xd8'))
  with urllib.request.urlopen(self.base+'/') as r:
   page=r.read().decode();self.assertIn('Request BMS services',page);self.assertNotIn('access code',page);self.assertIn('bms-logo.jpg',page);self.assertIn('qnp-logo.jpg',page)
  with urllib.request.urlopen(self.base+'/workspace') as r:self.assertIn('Staff sign in',r.read().decode())
  with urllib.request.urlopen(self.base+'/provider') as r:self.assertIn('Provider sign in',r.read().decode())
 def test_brand_scoping(self):
  b=dict(brand='BMS',service='Bookkeeping',state='IL',zip='60601',consent=True,company='Fictional BMS',email='bms@example.invalid',contact_name='Fictional Contact',business_phone='555-010-0123')
  q=dict(b,brand='QNP',service='Mobile notary',company='Fictional QNP',email='qnp@example.invalid');q.pop('contact_name')
  self.req('/bms/api/public-apply',q,expected=400)
  self.req('/bms/api/public-apply',b)
  self.req('/qnp/api/public-apply',q)
  self.assertEqual(list(self.req('/bms/api/options')['services']),['BMS'])
  roster=self.req('/bms/api/staff',token=server.ADMIN)
  self.assertEqual([x['brand'] for x in roster['providers']],['BMS'])
  self.assertTrue(all(x['entity']==roster['providers'][0]['id'] for x in roster['integrations']['recent']))
  qp=self.req('/qnp/api/staff',token=server.ADMIN)['providers'][0]
  self.assertIn('Credential information incomplete',qp['screening_flags'])
  self.req('/bms/api/provider/credential-review',dict(id=qp['id'],source='https://example.invalid',reference='test',reviewed=True),server.ADMIN,expected=400)
  for slug,other in [('bms','Quick Notary Public LLC'),('qnp','Bonita Multi-Services LLC')]:
   for path in ('/','/enroll','/workspace','/provider'):
    with urllib.request.urlopen(self.base+'/'+slug+path) as r:self.assertNotIn(other,r.read().decode())
 def test_public_brand_request(self):
  server.MODE='pilot'
  try:
   d=dict(brand='QNP',service='Mobile notary',state='TN',zip='37201',consent=True,contact='Synthetic Contact',email='fake@example.invalid',requested='Synthetic time',scope='Synthetic scope')
   self.req('/bms/api/public-request',d,expected=400)
   self.req('/qnp/api/public-request',dict(d,ssn='not allowed'),expected=400)
   self.assertNotIn('id',self.req('/qnp/api/public-request',d))
   self.req('/qnp/api/public-request',d)
   self.assertEqual(len(self.req('/qnp/api/staff',token=server.ADMIN)['jobs']),1)
   self.assertEqual(len(self.req('/bms/api/staff',token=server.ADMIN)['jobs']),0)
   self.assertIn('sync',[e['kind'] for e in self.req('/qnp/api/staff',token=server.ADMIN)['integrations']['recent']])
  finally:server.MODE='sandbox'
 def test_snapshot_restore(self):
  import sqlite3
  base=dict(brand='QNP',service='Mobile notary',state='TN',zip='37201',consent=True,company='Fictional Provider',email='provider@example.invalid')
  pid=self.req('/api/apply',base)['id']
  path=server.backup_verify()
  self.assertEqual(server.BACKUP_STATUS,'verified')
  from contextlib import closing
  with closing(sqlite3.connect(path)) as c:self.assertEqual(c.execute('SELECT id FROM providers').fetchone()[0],pid)
  self.assertEqual(self.req('/health')['snapshot_restore_check'],'verified')
 def test_failed_auth_limiter(self):
  server.AUTH_FAILURES.clear()
  try:
   for _ in range(20):self.req('/api/staff',token='synthetic-invalid',expected=403)
   self.req('/api/staff',token=server.ADMIN,expected=403)
  finally:server.AUTH_FAILURES.clear()
  self.req('/api/staff',token=server.ADMIN)

 def test_service_gates(self):
  base=dict(brand='BMS',service='Office rental',state='TN',zip='37201',consent=True,company='Fictional',email='f@example.invalid')
  self.req('/api/apply',base,expected=400)
  base['service']='Pre-settlement funding';self.req('/api/apply',base,expected=400)
  base['service']='Real estate';self.req('/api/apply',base,expected=400)
  base['service']='Business consulting';base['consent']=False;self.req('/api/apply',base,expected=400)
 def test_pilot_mode_isolation(self):
  server.MODE='pilot'
  with self.assertRaises(server.Problem): server.init()
  server.MODE='sandbox'
 def test_closed_pilot_intake(self):
  server.MODE='pilot'
  base=dict(brand='BMS',service='Bookkeeping',state='IL',zip='60601',company='Fictional',email='f@example.invalid',consent=True)
  self.req('/api/apply',base,expected=400)
  self.req('/api/apply',base,server.ADMIN)
  server.MODE='sandbox'
if __name__=='__main__':unittest.main()
