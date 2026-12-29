"""All fixtures fictional; local HTTP + temporary SQLite; mock Close calls only."""
from datetime import date,timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import os,time,urllib.request,unittest
import server,integrations,bms_network
from test_portal import Flow

class BMS(Flow):
 # Inherit test helper without repeating legacy tests in this suite.
 def setUp(self):
  super().setUp()
  self.baseapp=dict(brand='BMS',service='HVAC',state='FL',zip='34135',consent=True,company='Fictional HVAC',email='provider@example.invalid',contact_name='Fictional Contact',business_phone='555-010-0123',insurance_declared='Insured',credential_type='Fictional qualification',credential_authority='Fictional issuer',declared_expiry=self.future(365))
  self.basereq=dict(brand='BMS',service='HVAC',state='FL',zip='34135',consent=True,contact='Fictional Customer',email='customer@example.invalid',requested='2030-01-03 Morning Eastern',scope='Fictional service',intake_phone='555-010-0124',submission_key='fictional_submission_0001')
 def future(self,days=30):return (date.today()+timedelta(days=days)).isoformat()
 def roster(self):return self.req('/bms/api/staff',token=server.ADMIN)
 def apply(self,i=0,**kw):
  d=dict(self.baseapp,company=f'Fictional HVAC {i}',email=f'p{i}@example.invalid');d.update(kw)
  self.req('/bms/api/public-apply',d);return next(p['id'] for p in self.roster()['providers'] if p['email']==d['email'])
 def approve(self,p,ack=True):
  self.req('/bms/api/provider/credential-review',dict(id=p,source='https://example.invalid/registry',reference='fictional-check',reviewed=True,scope_and_jurisdiction_verified=True,verified_expiry=self.future()),server.ADMIN)
  t=self.req('/bms/api/provider/approve',dict(id=p,credentials=True,agreement=True,insurance=True,payout_ready=True,owner_approved=True,expiry=self.future(),reference='fictional-owner',rate=10000),server.OWNER)['provider_token']
  if ack:self.req('/bms/api/provider/handbook',dict(acknowledged=True,agreement_acknowledged=True,version=bms_network.HANDBOOK_VERSION),t)
  return t
 def job(self,**kw):
  d=dict(self.basereq);d.update(kw);self.req('/bms/api/public-request',d);return next(j['id'] for j in self.roster()['jobs'] if j['scope']==d['scope'])
 def act(self,j,a,expected=200,**kw):return self.req('/bms/api/job',dict(id=j,action=a,**kw),server.ADMIN,expected)
 def pay(self,j):
  self.act(j,'quote',quote=20000,cost=10000,fees=1000,customer_agreed=True,lawful_scope=True)
  self.act(j,'verify_payment',reference='fictional-'+j,amount=20000,brand='BMS',settled=True,no_dispute=True,merchant_account='acct_testBMS')
 def offers(self,t):return self.req('/bms/api/provider',token=t)['offers']
 def respond(self,t,j,offer,action='accept',expected=200):return self.req('/bms/api/provider/respond',dict(id=j,action=action,offer_token=offer),t,expected)
 def test_bms_public_gate_and_contact_validation(self):
  server.MODE='pilot'
  try:
   with patch.dict(os.environ,{'OPS_BMS_PUBLIC_INTAKE':'no','OPS_BMS_PUBLIC_ENROLLMENT':'no'}):
    self.req('/bms/api/public-apply',self.baseapp,expected=400);self.req('/bms/api/public-request',self.basereq,expected=400)
   with patch.dict(os.environ,{'OPS_BMS_PUBLIC_INTAKE':'no','OPS_BMS_PUBLIC_ENROLLMENT':'yes'}):
    self.req('/bms/api/public-request',self.basereq,expected=400)
    self.req('/bms/api/public-apply',dict(self.baseapp,contact_name=''),expected=400)
    self.req('/bms/api/public-apply',dict(self.baseapp,ssn='not allowed'),expected=400)
    with ThreadPoolExecutor(max_workers=6) as ex:list(ex.map(lambda _:self.req('/bms/api/public-apply',self.baseapp),range(6)))
    self.req('/bms/api/public-apply',dict(self.baseapp,email='PROVIDER@example.invalid'))
    self.assertEqual(len(self.roster()['providers']),0)
    self.assertEqual(self.roster()['integrations']['counts'],{})
    self.assertNotIn('enrollment_review',self.roster())
    self.assertNotIn('enrollment_review',self.req('/qnp/api/staff',token=server.OWNER))
    self.assertNotIn('enrollment_review',self.req('/api/staff',token=server.OWNER))
    self.req('/bms/api/staff',expected=403)
    owner=self.req('/bms/api/staff',token=server.OWNER)
    self.assertEqual(len(owner['enrollment_review']),1)
    ref=owner['enrollment_review'][0]['id']
    with server.db() as c:
     integrations.init(c)
     self.assertEqual(c.execute('SELECT COUNT(*) FROM integration_events').fetchone()[0],0)
     self.assertEqual(c.execute('SELECT COUNT(*) FROM financial_events').fetchone()[0],0)
    review=dict(id=ref,action='accept',reference='fictional verification',verified=True)
    self.req('/bms/api/enrollment/review',review,expected=400)
    self.req('/bms/api/enrollment/review',review,server.ADMIN,400)
    self.req('/qnp/api/enrollment/review',review,server.OWNER,400)
    self.req('/api/enrollment/review',review,server.OWNER,400)
    self.req('/bms/api/enrollment/review',dict(review,verified=False),server.OWNER,400)
    p=self.req('/bms/api/enrollment/review',review,server.OWNER)['id']
    self.req('/bms/api/enrollment/review',review,server.OWNER,400)
    self.assertEqual(self.roster()['providers'][0]['id'],p)
    self.assertEqual(self.roster()['providers'][0]['status'],'applied')
    self.assertEqual(self.roster()['integrations']['counts'],{'queued':2})
    self.assertEqual(self.req('/bms/api/staff',token=server.OWNER)['enrollment_review'],[])
    self.req('/bms/api/public-apply',self.baseapp)
    self.assertEqual(self.req('/bms/api/staff',token=server.OWNER)['enrollment_review'],[])
    self.req('/bms/api/public-apply',dict(self.baseapp,email='other@example.invalid'))
    other=self.req('/bms/api/staff',token=server.OWNER)['enrollment_review'][0]['id']
    self.req('/bms/api/enrollment/review',dict(review,id=other),server.OWNER,400)
    self.req('/bms/api/enrollment/review',dict(id=other,action='discard'),server.OWNER)
    self.assertEqual(len(self.roster()['providers']),1)
    self.assertEqual(self.roster()['integrations']['counts'],{'queued':2})
    self.req('/bms/api/public-apply',dict(self.baseapp,email='stale@example.invalid'))
    with server.db() as c:
     c.execute("UPDATE bms_enrollment_review SET created_at=datetime('now','-31 days')")
     bms_network.sweep(c,int(time.time()),server.audit)
    self.assertEqual(self.req('/bms/api/staff',token=server.OWNER)['enrollment_review'],[])
  finally:server.MODE='sandbox'
 def test_bms_customer_idempotency(self):
  with ThreadPoolExecutor(max_workers=6) as ex:list(ex.map(lambda _:self.req('/bms/api/public-request',self.basereq),range(6)))
  self.assertEqual(len(self.roster()['jobs']),1)
  self.req('/bms/api/public-request',dict(self.basereq,scope='different'),expected=400)
  self.req('/bms/api/public-request',dict(self.basereq,submission_key='new_submission_0002',scope=' FICTIONAL  service '))
  self.assertEqual(len(self.roster()['jobs']),1)
  self.req('/bms/api/public-request',dict(self.basereq,submission_key='new_submission_0003',scope='another fictional service'))
  self.assertEqual(len(self.roster()['jobs']),2)
 def test_bms_onboarding_is_not_automatic_activation(self):
  p=self.apply();j=self.job();self.pay(j)
  args=dict(id=p,credentials=True,agreement=True,insurance=True,payout_ready=True,owner_approved=True,expiry=self.future(),reference='fictional',rate=10000)
  self.req('/bms/api/provider/approve',args,server.OWNER,400)
  self.req('/bms/api/provider/credential-review',dict(id=p,source='https://example.invalid',reference='fake',reviewed=True,scope_and_jurisdiction_verified=False,verified_expiry=self.future()),server.ADMIN,400)
  t=self.approve(p,False)
  self.assertEqual(self.roster()['providers'][0]['status'],'approved')
  self.assertEqual(self.act(j,'broadcast')['offer_count'],0)
  self.req('/bms/api/provider/handbook',dict(acknowledged=True,agreement_acknowledged=True,version='old'),t,400)
  self.req('/bms/api/provider/handbook',dict(acknowledged=True,agreement_acknowledged=True,version=bms_network.HANDBOOK_VERSION),t)
  self.assertEqual(self.roster()['providers'][0]['status'],'active')
  self.assertEqual(self.act(j,'broadcast')['offer_count'],1)
 def test_bms_first_acceptance_concurrent_replay_and_reassign(self):
  ids=[self.apply(i) for i in range(6)];ts=[self.approve(p) for p in ids]
  self.req('/bms/api/provider/availability',{'available':False},ts[5])
  j=self.job();self.pay(j)
  self.act(j,'offer',400,provider_id=ids[0]);self.assertEqual(self.act(j,'broadcast')['offer_count'],5)
  offers=[self.offers(t)[0] for t in ts[:5]]
  for o in offers:self.assertNotIn('contact',o);self.assertNotIn('email',o);self.assertNotIn('intake_phone',o)
  self.assertEqual(self.offers(ts[5]),[])
  with ThreadPoolExecutor(max_workers=5) as ex:results=list(ex.map(lambda pair:self.respond(pair[0],j,pair[1]['offer_token'])['status'],zip(ts[:5],offers)))
  self.assertEqual(results.count('winner'),1);self.assertEqual(results.count('backup'),4)
  winner=results.index('winner');self.assertEqual(self.respond(ts[winner],j,offers[winner]['offer_token'])['status'],'winner')
  roster=self.roster();self.assertEqual(sum(o['status']=='winner' for o in roster['job_offers']),1)
  first=next(o['provider_id'] for o in roster['job_offers'] if o['status']=='backup')
  data=dict(provider_id=first,reference='fictional-withdrawal',settled=True,no_dispute=True,backup_confirmed=True)
  self.act(j,'reassign',400,**data);self.act(j,'reassign',winner_revoked=True,**data)
  self.assertEqual(self.roster()['jobs'][0]['provider_id'],first)
  self.act(j,'start');self.act(j,'reassign',400,winner_revoked=True,**data)
 def test_bms_expired_offer_cannot_win_new_round(self):
  p=self.apply();t=self.approve(p);j=self.job();self.pay(j);self.act(j,'broadcast');old=self.offers(t)[0]['offer_token']
  with server.db() as c:c.execute('UPDATE job_offers SET expires_at=? WHERE job_id=?',(int(time.time())-1,j))
  self.respond(t,j,old,expected=400);self.assertEqual(self.roster()['jobs'][0]['status'],'paid')
  self.act(j,'broadcast');new=self.offers(t)[0]['offer_token'];self.assertNotEqual(old,new)
  self.respond(t,j,old,expected=400);self.assertEqual(self.respond(t,j,new)['status'],'winner')
 def test_bms_no_double_booking_same_window(self):
  p=self.apply();t=self.approve(p);j1=self.job();j2=self.job(scope='Fictional second service',submission_key='fictional_submission_002')
  self.pay(j1);self.pay(j2);self.act(j1,'broadcast');self.act(j2,'broadcast')
  os={o['id']:o['offer_token'] for o in self.offers(t)}
  self.respond(t,j1,os[j1]);self.respond(t,j2,os[j2],expected=400)
  self.assertEqual(sum(j['status']=='assigned' for j in self.roster()['jobs']),1)
 def test_bms_unresolved_crm_create_blocks_identity(self):
  self.apply(0);self.apply(1,company='Fictional other category',email='p0@example.invalid',service='Cleaning')
  calls=[]
  def fake(method,path,payload=None,mutating=False):
   calls.append((method,path))
   if path=='data/search/':return {'data':[]}
   if method=='POST' and path=='lead/':raise integrations.Review('Mock lost response after write')
   raise AssertionError(path)
  for _ in range(6):integrations.process_one(server.db,'sandbox',fake,force=True)
  self.assertEqual(calls.count(('POST','lead/')),1)
  with server.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM close_identity_review').fetchone()[0],1)
 def test_bms_mock_crm_provider_and_job_upsert(self):
  p=self.apply();t=self.approve(p);j=self.job()
  calls=[];leads={};opps={};
  def fake(method,path,payload=None,mutating=False):
   calls.append((method,path,payload))
   if path=='data/search/':
    return {'data':[{'lead_id':l['id'],'emails':l['contacts'][0]['emails']} for l in leads.values()] if payload['_fields'].get('contact') else []}
   if method=='POST' and path=='lead/':
    lid='lead_mock'+str(len(leads));leads[lid]={'id':lid,'contacts':payload['contacts'],'opportunities':[]};return leads[lid]
   if path.startswith('lead/'):
    lead=leads[path.split('/')[1]]
    if method=='PUT':lead.update(payload)
    return lead
   if method=='POST' and path=='opportunity/':
    oid='oppo_mock'+str(len(opps));opps[oid]={'id':oid,**payload};leads[payload['lead_id']]['opportunities'].append(opps[oid]);return opps[oid]
   if method=='PUT' and path.startswith('opportunity/'):
    opp=opps[path.split('/')[1]];opp.update(payload);return opp
   if method=='POST' and path=='activity/email/':return {'id':'acti_mock'}
   if method=='GET' and path.startswith('activity/email/'):return {'status':'sent'}
   raise AssertionError((method,path))
  with server.db() as c:
   first=integrations.sync(c,p,fake);second=integrations.sync(c,p,fake);self.assertEqual(first,second)
   job_first=integrations.sync(c,j,fake);job_second=integrations.sync(c,j,fake);self.assertEqual(job_first,job_second)
   self.assertEqual(len(leads),2);self.assertEqual(len(opps),2)
   self.assertEqual(opps[first]['status_id'],integrations.PSTAGES['active'])
   self.assertEqual(opps[job_first]['status_id'],integrations.JSTAGES['request'])
   self.assertEqual(opps[first]['custom.'+integrations.OPP_FIELDS['brand']],'BMS')
   self.assertEqual(opps[job_first]['custom.'+integrations.OPP_FIELDS['ref']],j)
  self.assertEqual(sum(x[:2]==('POST','lead/') for x in calls),2)
  self.assertEqual(sum(x[:2]==('POST','opportunity/') for x in calls),2)
 def test_bms_existing_recruitment_no_reference_blocks_all_mutations(self):
  p=self.apply()
  calls=[]
  lead={'id':'lead_existing','contacts':[{'emails':[{'email':'p0@example.invalid'}]}],
        'opportunities':[{'id':'oppo_legacy','status_id':'stat_legacy_introduction_sent','custom.'+integrations.OPP_FIELDS['brand']:'BMS','custom.'+integrations.OPP_FIELDS['service']:'HVAC'}]}
  def fake(method,path,payload=None,mutating=False):
   calls.append((method,path,mutating))
   if path=='data/search/':return {'data':[{'lead_id':lead['id'],'emails':lead['contacts'][0]['emails']}]}
   if method=='GET' and path.startswith('lead/'):return lead
   raise AssertionError('Unreconciled legacy record must not be mutated')
  with server.db() as c:
   with self.assertRaisesRegex(integrations.Review,'Unlinked network opportunity'):integrations.sync(c,p,fake)
  self.assertFalse(any(m for _,_,m in calls))
 def test_bms_cross_brand_crm_no_mutation(self):
  p=self.apply();calls=[]
  lead={'id':'lead_existing','contacts':[{'emails':[{'email':'p0@example.invalid'}]}],
        'opportunities':[{'id':'oppo_qnp','custom.'+integrations.OPP_FIELDS['brand']:'QNP'}]}
  def fake(method,path,payload=None,mutating=False):
   calls.append((method,path,mutating))
   if path=='data/search/':return {'data':[{'lead_id':lead['id'],'emails':lead['contacts'][0]['emails']}]}
   if method=='GET' and path.startswith('lead/'):return lead
   raise AssertionError('Other-brand record must not be mutated')
  with server.db() as c:
   with self.assertRaisesRegex(integrations.Review,'Cross-brand Close'):integrations.sync(c,p,fake)
  self.assertFalse(any(m for _,_,m in calls))
 def test_bms_stale_offer_notification_skipped(self):
  p=self.apply();t=self.approve(p);j=self.job();self.pay(j);self.act(j,'broadcast')
  with server.db() as c:
   e=dict(c.execute("SELECT * FROM integration_events WHERE kind='offer' AND entity=?",(j,)).fetchone());c.execute('UPDATE job_offers SET expires_at=? WHERE job_id=?',(int(time.time())-1,j))
  self.act(j,'broadcast')
  with server.db() as c:
   def never(*a,**kw):raise AssertionError('Stale notice must not call external API')
   self.assertEqual(integrations.notification(c,e,never),'obsolete')
 def test_bms_expiry_suspends_and_revokes(self):
  p=self.apply();t=self.approve(p)
  with server.db() as c:c.execute('UPDATE providers SET expiry=? WHERE id=?',((date.today()-timedelta(days=1)).isoformat(),p))
  self.req('/bms/api/provider/availability',{'available':True},t,400)
  self.assertEqual(self.roster()['providers'][0]['status'],'suspended')
  self.req('/bms/api/provider',token=t,expected=403)
 def test_bms_crm_and_external_flags_default_off(self):
  self.apply();calls=[]
  def never(*args):calls.append(args);raise AssertionError('BMS flags off')
  with patch.object(integrations,'RUNTIME_READY',True),patch.dict(os.environ,{'OPS_CLOSE_API_KEY':'fictional_not_a_key','OPS_CLOSE_SYNC':'yes','OPS_CLOSE_EMAIL':'yes','OPS_BMS_CRM_SYNC':'no','OPS_BMS_EXTERNAL_EMAIL':'no'}):
   self.assertFalse(integrations.config()['bms_crm']);self.assertFalse(integrations.config()['bms_email'])
   self.assertFalse(integrations.process_one(server.db,'pilot',never));self.assertEqual(calls,[])
 def test_bms_approved_mapping_isolated_and_fail_closed(self):
  legacy={'applied':'stat_fakeApplied','active':'stat_fakeActive','suspended':'stat_fakeSuspended'}
  env={'OPS_CLOSE_API_KEY':'fictional_not_a_key','OPS_CLOSE_SYNC':'yes','OPS_CLOSE_EMAIL':'yes','OPS_BMS_CRM_SYNC':'yes','OPS_BMS_EXTERNAL_EMAIL':'yes'}
  with patch.object(integrations,'RUNTIME_READY',True),patch.object(integrations,'PSTAGES',legacy),patch.dict(os.environ,env):
   with patch.dict(os.environ,{'OPS_BMS_APPROVED_STAGE':''}):
    self.assertTrue(integrations.config()['crm']);self.assertFalse(integrations.bms_mapping_ready());self.assertFalse(integrations.config()['bms_crm']);self.assertFalse(integrations.config()['bms_email'])
   with patch.dict(os.environ,{'OPS_BMS_APPROVED_STAGE':'invalid'}):self.assertFalse(integrations.config()['bms_crm'])
   with patch.dict(os.environ,{'OPS_BMS_APPROVED_STAGE':'stat_fakeApproved'}):
    self.assertEqual(integrations.bms_provider_stages()['approved'],'stat_fakeApproved');self.assertTrue(integrations.config()['bms_crm']);self.assertTrue(integrations.config()['bms_email']);self.assertNotIn('approved',integrations.PSTAGES)
 def test_bms_payment_preservation_and_owner_payout(self):
  p=self.apply();t=self.approve(p);j=self.job();other=self.job(scope='Second synthetic task',submission_key='fictional_key_other_002')
  for jid in (j,other):self.act(jid,'quote',quote=20000,cost=10000,fees=1000,customer_agreed=True,lawful_scope=True)
  payment=dict(reference='fictional-bank-ref',amount=20000,brand='BMS',settled=True,no_dispute=True,merchant_account='acct_testBMS')
  self.act(j,'verify_payment',400,**dict(payment,merchant_account='acct_testQNP'))
  self.act(j,'verify_payment',400,**dict(payment,amount=19999))
  self.act(j,'verify_payment',**payment);self.act(other,'verify_payment',400,**payment)
  self.act(j,'broadcast');self.respond(t,j,self.offers(t)[0]['offer_token']);self.act(j,'start');self.act(j,'complete',verified=True,reference='fictional-QA')
  args=dict(id=j,action='approve_payout',reference='fictional-approval',owner_approved=True,no_dispute=True,settled=True)
  self.req('/bms/api/job',args,server.ADMIN,400);self.req('/bms/api/job',args,server.OWNER)
  payout=dict(id=j,action='record_payout',reference='fictional-remittance',amount=10000,brand='BMS',actual_remittance=True,no_dispute=True,settled=True)
  self.req('/bms/api/job',payout,server.OWNER);self.req('/bms/api/job',payout,server.OWNER,400)
  ledger=self.roster()['financial_events'];self.assertEqual(sum(e['kind']=='payment_verified' for e in ledger),1);self.assertEqual(sum(e['kind']=='payout_recorded' for e in ledger),1)
 def test_bms_no_real_transport_in_forced_test(self):
  with self.assertRaises(integrations.Review):integrations.process_one(server.db,'sandbox',force=True)
 def test_bms_origin_guard(self):
  r=urllib.request.Request(self.base+'/bms/api/public-request',headers={'Origin':'https://unrelated.example.invalid','Content-Type':'application/json'},data=b'{}')
  with self.assertRaises(urllib.error.HTTPError) as cm:urllib.request.urlopen(r)
  self.assertEqual(cm.exception.code,400)
 def test_bms_brand_isolation(self):
  self.req('/qnp/api/public-apply',self.baseapp,expected=400)
  p=self.apply();t=self.approve(p)
  self.req('/qnp/api/provider',token=t,expected=403)
  self.assertEqual(self.req('/qnp/api/staff',token=server.ADMIN)['providers'],[])

 def test_customer_secure_review_cutover(self):
  server.MODE='pilot'
  try:
   with patch.dict(os.environ,{'OPS_BMS_PUBLIC_INTAKE':'yes'}):
    with ThreadPoolExecutor(max_workers=5) as ex:list(ex.map(lambda _:self.req('/bms/api/public-request',self.basereq),range(5)))
    self.req('/bms/api/public-request',dict(self.basereq,submission_key='another_submission_0002',scope=' FICTIONAL   service '))
    self.req('/bms/api/public-request',dict(self.basereq,scope='different'),expected=400)
    self.req('/bms/api/public-request',dict(self.basereq,ssn='forbidden'),expected=400)
    self.req('/bms/api/request',self.basereq,expected=400)
    self.assertEqual(self.roster()['jobs'],[])
    self.assertEqual(self.roster()['integrations']['counts'],{})
    self.assertNotIn('customer_review',self.roster())
    owner=self.req('/bms/api/staff',token=server.OWNER)
    self.assertEqual(len(owner['customer_review']),1)
    rid=owner['customer_review'][0]['id']
    review=dict(id=rid,action='accept',reference='verified fictional contact',verified=True)
    self.req('/bms/api/customer/review',review,server.ADMIN,400)
    self.req('/qnp/api/customer/review',review,server.OWNER,400)
    self.req('/api/customer/review',review,server.OWNER,400)
    self.req('/bms/api/customer/review',dict(review,verified=False),server.OWNER,400)
    j=self.req('/bms/api/customer/review',review,server.OWNER)['id']
    self.req('/bms/api/customer/review',review,server.OWNER,400)
    self.req('/bms/api/public-request',self.basereq)
    self.req('/bms/api/public-request',dict(self.basereq,submission_key='third_submission_0003'))
    owner=self.req('/bms/api/staff',token=server.OWNER)
    self.assertEqual(owner['customer_review'],[])
    self.assertEqual(len(owner['jobs']),1)
    self.assertEqual(owner['jobs'][0]['id'],j)
    self.assertEqual(owner['jobs'][0]['intake_phone'],self.basereq['intake_phone'])
    self.assertEqual(owner['integrations']['counts'],{'queued':1})
    self.assertEqual(owner['financial_events'],[])
    self.req('/bms/api/public-request',dict(self.basereq,submission_key='fourth_submission_0004',scope='another request'))
    with server.db() as c:c.execute("UPDATE bms_customer_review SET created_at=datetime('now','-31 days')")
    self.req('/bms/api/public-request',self.basereq)
    self.assertEqual(self.req('/bms/api/staff',token=server.OWNER)['customer_review'],[])
  finally:server.MODE='sandbox'
 def test_individual_owner_staff_mfa_and_scope(self):
  import bms_auth,base64
  pw='Fictional-long-password-42'
  def confirm(r):
   secret=base64.b32decode(r['secret']);otp=bms_auth.otp(secret,int(time.time())//30)
   return self.req('/bms/api/auth/finish',dict(setup_token=r['setup_token'],otp=otp)),otp
  with patch.dict(os.environ,{'OPS_BMS_MFA_SETUP':'yes','OPS_BMS_OWNER_EMAIL':'owner@example.invalid'}):
   self.assertTrue(self.req('/bms/api/options')['bms_mfa_setup'])
   data=dict(kind='owner',identifier='owner@example.invalid',name='Fictional Owner',code=server.OWNER,password=pw)
   self.req('/qnp/api/auth/start',data,expected=400)
   self.req('/bms/api/auth/start',dict(data,code='wrong'*10),expected=400)
   setup=self.req('/bms/api/auth/start',data)
   self.req('/bms/api/auth/finish',dict(setup_token=setup['setup_token'],otp='invalid'),expected=400)
   result,otp=confirm(setup);t=result['token']
   self.assertEqual(len(result['recovery_codes']),10)
   self.assertTrue(self.req('/bms/api/options')['bms_mfa_enforced'])
   self.req('/bms/api/auth/start',data,expected=400)
   self.req('/bms/api/staff',token=server.OWNER,expected=403)
   self.req('/bms/api/staff',token=server.ADMIN,expected=403)
   self.req('/qnp/api/staff',token=t,expected=403)
   self.assertEqual(self.req('/api/staff',token=server.OWNER)['brand'],'QNP')
   self.req('/qnp/api/staff',token=server.OWNER)
   self.assertEqual(self.req('/bms/api/staff',token=t)['role'],'owner')
   invitation=dict(email='staff@example.invalid',name='Fictional Staff',verified=True)
   self.req('/bms/api/auth/invite',invitation,server.OWNER,400)
   invite=self.req('/bms/api/auth/invite',invitation,t)
   st,_=confirm(self.req('/bms/api/auth/start',dict(kind='staff',identifier=invite['identifier'],code=invite['code'],password=pw)))
   self.assertEqual(self.req('/bms/api/staff',token=st['token'])['role'],'staff')
   self.req('/bms/api/auth/invite',invitation,st['token'],400)
   self.req('/bms/api/auth/revoke',dict(identifier=invite['identifier'],confirmed=True),t)
   self.req('/bms/api/staff',token=st['token'],expected=403)
   self.req('/bms/api/auth/login',dict(identifier=data['identifier'],password=pw,otp=otp),expected=400)
   login=dict(identifier=data['identifier'],password=pw,otp=result['recovery_codes'][0])
   second=self.req('/bms/api/auth/login',login)['token']
   self.req('/bms/api/auth/login',login,expected=400)
   self.req('/bms/api/auth/logout',{},second);self.req('/bms/api/staff',token=second,expected=403)
   with server.db() as c:c.execute("UPDATE bms_auth_sessions SET last_seen=0")
   self.req('/bms/api/staff',token=t,expected=403)
   self.assertEqual(bms_auth.otp(b'12345678901234567890',1),'287082')
   from pathlib import Path
   key=Path(server.DB).parent/'bms-mfa.key'
   self.assertTrue(key.exists());self.assertEqual(key.stat().st_mode & 0o077,0)
   self.assertTrue((key.parent/'backups'/'bms-mfa.key').exists())
   self.assertTrue(server.backup_verify().exists())
   key.unlink()
   self.req('/bms/api/auth/login',dict(identifier=data['identifier'],password=pw,otp=result['recovery_codes'][1]),expected=400)
 def test_individual_provider_mfa_and_dispatch(self):
  import bms_auth,base64
  p=self.apply();inv=self.approve(p,False);j=self.job();self.pay(j)
  with patch.dict(os.environ,{'OPS_BMS_MFA_SETUP':'yes','OPS_BMS_OWNER_EMAIL':'owner@example.invalid'}):
   self.req('/bms/api/provider',token=inv,expected=403)
   self.assertEqual(self.act(j,'broadcast')['offer_count'],0)
   d=dict(kind='provider',identifier=p,code=inv,password='Fictional-long-password-42')
   setup=self.req('/bms/api/auth/start',d)
   otp=bms_auth.otp(base64.b32decode(setup['secret']),int(time.time())//30)
   result=self.req('/bms/api/auth/finish',dict(setup_token=setup['setup_token'],otp=otp));token=result['token']
   self.req('/bms/api/auth/start',d,expected=400)
   self.req('/bms/api/provider/handbook',dict(acknowledged=True,agreement_acknowledged=True,version=bms_network.HANDBOOK_VERSION),token)
   self.assertEqual(self.act(j,'broadcast')['offer_count'],1)
   offer=self.offers(token)[0]
   self.assertEqual(self.respond(token,j,offer['offer_token'])['status'],'winner')
   self.req('/qnp/api/provider',token=token,expected=403)

if __name__=='__main__':unittest.main()

# Keep legacy test selection separate; only BMS-specific methods run in this class.
for _name in tuple(n for n in dir(Flow) if n.startswith('test_')):setattr(BMS,_name,None)
del Flow
