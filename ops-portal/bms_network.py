"""BMS-only public intake and dispatch safeguards. No network calls or payment writes."""
import hashlib, json, os, re, time
from datetime import date, datetime, timedelta, timezone

BMS_CATEGORIES=('Plumbing','HVAC','Electrical','Landscaping','General maintenance','Facility services','Accounting','Sales consulting','Website development')
REGULATED={'Plumbing','HVAC','Electrical','Accounting','Tax preparation','Wedding officiant'}
HANDBOOK_VERSION='BMS-2026-12-28-v1'
OFFER_SECONDS=2*60*60

def enabled(mode):
    return mode=='sandbox' or os.environ.get('OPS_BMS_PUBLIC_INTAKE')=='yes'

def enrollment_enabled(mode):
    # Separate enrollment from customer intake. Never turn on the latter implicitly.
    return mode=='sandbox' or os.environ.get('OPS_BMS_PUBLIC_ENROLLMENT')=='yes'

def normalize(s):
    return ' '.join((s or '').split()).casefold()

def digest(d):
    return hashlib.sha256(json.dumps(d,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def init(c):
    for table,columns in {
        'providers': {'contact_name':'TEXT','business_website':'TEXT','insurance_declared':'TEXT','application_notes':'TEXT','handbook_version':'TEXT','agreement_ack':'TEXT','verified_expiry':'TEXT'},
        'jobs': {'intake_phone':'TEXT','intake_key':'TEXT'},
        'job_offers': {'round_token':'TEXT','expires_at':'INTEGER'},
    }.items():
        existing={r['name'] for r in c.execute('PRAGMA table_info('+table+')')}
        for field,kind in columns.items():
            if field not in existing:c.execute(f'ALTER TABLE {table} ADD COLUMN {field} {kind}')
    c.execute('''CREATE TABLE IF NOT EXISTS bms_enrollment_review (
        id TEXT PRIMARY KEY, identity_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
        email_hash TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    c.execute('CREATE INDEX IF NOT EXISTS bms_enrollment_age ON bms_enrollment_review(created_at)')
    c.execute('''CREATE TABLE IF NOT EXISTS bms_customer_review (
        id TEXT PRIMARY KEY, identity_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
        email_hash TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    c.execute('CREATE INDEX IF NOT EXISTS bms_customer_age ON bms_customer_review(created_at)')
    c.execute('''CREATE TABLE IF NOT EXISTS bms_customer_submissions (
        submission_key TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, entity TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS bms_intake_key ON jobs(brand,intake_key) WHERE intake_key IS NOT NULL')
    c.execute('CREATE TABLE IF NOT EXISTS bms_submission_keys(key TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, entity TEXT NOT NULL)')

def screening(p):
    flags=[]
    if p['service'] in REGULATED and not all(p.get(k) for k in ('credential_type','credential_authority','declared_expiry')):
        flags.append('Jurisdiction and applicable credential review required')
    if not p.get('contact_name'):flags.append('Contact person missing')
    if not p.get('business_phone'):flags.append('Business phone missing')
    if not p.get('insurance_declared'):flags.append('Insurance declaration missing')
    if p.get('status')=='approved':flags.append('Agreement and handbook acknowledgments pending')
    return flags

def ready(p):
    return bool(p.get('verification_source') and p.get('verified_at') and p.get('verified_expiry') and p.get('handbook_version')==HANDBOOK_VERSION and p.get('agreement_ack'))

def same_window_conflict(c,p,j):
    # Exact scheduling-window conflict guard; operator still verifies real calendar overlap.
    rows=c.execute("SELECT j.id,j.requested FROM jobs j JOIN providers p ON p.id=j.provider_id WHERE j.brand='BMS' AND p.email=? AND j.id<>? AND j.status IN ('assigned','in_progress','held')",(p['email'],j['id']))
    return any(normalize(r['requested'])==normalize(j['requested']) for r in rows)

def sweep(c,now,audit):
    # Minimize retention of unverified business-contact submissions.
    c.execute("DELETE FROM bms_enrollment_review WHERE created_at < datetime('now','-30 days')")
    c.execute("DELETE FROM bms_customer_review WHERE created_at < datetime('now','-30 days')")
    c.execute("DELETE FROM bms_customer_submissions WHERE created_at < datetime('now','-30 days')")
    today=date.today().isoformat()
    # A provider expiring mid-assignment is blocked from new acceptances and flagged for staff review;
    # the system does not assign a second provider or create payment activity.
    for p in c.execute("SELECT id FROM providers WHERE brand='BMS' AND status IN ('active','approved') AND expiry IS NOT NULL AND expiry<?",(today,)).fetchall():
        c.execute("UPDATE providers SET status='suspended',token_hash=NULL WHERE id=?",(p['id'],));audit(c,p['id'],'suspended','credential-expiry')
    for p in c.execute("SELECT id,expiry FROM providers WHERE brand='BMS' AND status IN ('active','approved') AND expiry>=? AND expiry<=?",(today,(date.today()+timedelta(days=30)).isoformat())).fetchall():
        k='credential-reminder:'+p['id']+':'+p['expiry']
        c.execute("INSERT OR IGNORE INTO integration_events(event_key,kind,entity,recipient) VALUES(?,?,?,?)",(k,'credential_reminder',p['id'],p['id']))
    expired=c.execute("SELECT DISTINCT j.id,j.status FROM jobs j JOIN job_offers o ON o.job_id=j.id WHERE j.brand='BMS' AND j.status IN ('offered','assigned') AND o.status='pending' AND o.expires_at IS NOT NULL AND o.expires_at<=?",(now,)).fetchall()
    for j in expired:
        c.execute("UPDATE job_offers SET status='expired' WHERE job_id=? AND status='pending' AND expires_at<=?",(j['id'],now))
        if j['status']=='offered' and not c.execute("SELECT 1 FROM job_offers WHERE job_id=? AND status='pending'",(j['id'],)).fetchone():
            c.execute("UPDATE jobs SET status='paid',provider_id=NULL WHERE id=?",(j['id'],));audit(c,j['id'],'dispatch_expired_unfilled','system')
        else:audit(c,j['id'],'offer_window_expired','system')
