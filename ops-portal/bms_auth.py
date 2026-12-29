"""BMS-only named account enrollment, RFC 6238 TOTP, and revocable sessions.
No external communications, payments, or dependency on shared QNP credentials.
The TOTP derivation key lives outside SQLite on the existing protected disk.
"""
import base64, hashlib, hmac, os, re, secrets, struct, time
from pathlib import Path

class AuthError(Exception): pass
def check(ok,msg='Authentication failed'):
    if not ok: raise AuthError(msg)
def enabled(): return os.environ.get('OPS_BMS_MFA_SETUP')=='yes'
def enforced(c):
    return bool(c.execute("SELECT 1 FROM bms_auth_state WHERE key='enforced' AND value='yes'").fetchone())
def configured(c): return enabled() or enforced(c)
def digest(value): return hashlib.sha256(value.encode()).hexdigest()
def now(): return int(time.time())
def valid_identifier(value):
    return isinstance(value,str) and 3<=len(value)<=160 and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+|PR-[0-9a-f]{16}',value,re.I)
def email(value):
    check(isinstance(value,str) and len(value)<=160 and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',value),'Valid named business email required')
    return value.strip().lower()
def identity(value):
    check(valid_identifier(value),'Invalid sign-in identifier')
    return value.upper()[:3]+value[3:].lower() if value.upper().startswith('PR-') else value.lower()
def text(value,n=120):
    check(isinstance(value,str) and 0<len(value.strip())<=n,'Invalid input')
    return value.strip()
def init(c):
    # Do not commit from inside auth transactions.
    c.execute("CREATE TABLE IF NOT EXISTS bms_auth_state(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
    c.execute("""CREATE TABLE IF NOT EXISTS bms_accounts (
      id TEXT PRIMARY KEY, identifier TEXT NOT NULL UNIQUE, name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('owner','staff','provider')),
      provider_id TEXT UNIQUE REFERENCES providers(id), email TEXT NOT NULL, salt TEXT NOT NULL, password_hash TEXT NOT NULL,
      last_totp INTEGER NOT NULL DEFAULT -1, enabled INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS bms_auth_setup (
      token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, identifier TEXT NOT NULL UNIQUE, name TEXT NOT NULL, role TEXT NOT NULL,
      provider_id TEXT, email TEXT NOT NULL, salt TEXT NOT NULL,password_hash TEXT NOT NULL, expires INTEGER NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS bms_auth_invites (
      token_hash TEXT PRIMARY KEY, identifier TEXT NOT NULL UNIQUE, name TEXT NOT NULL, email TEXT NOT NULL, expires INTEGER NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS bms_auth_sessions (
      token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES bms_accounts(id) ON DELETE CASCADE,
      expires INTEGER NOT NULL, last_seen INTEGER NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS bms_auth_recovery (
      code_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES bms_accounts(id) ON DELETE CASCADE)""")
    c.execute("""CREATE TABLE IF NOT EXISTS bms_auth_attempts (
      bucket TEXT PRIMARY KEY, count INTEGER NOT NULL, expires INTEGER NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS bms_sessions_account ON bms_auth_sessions(account_id)")
def prune(c,t=None):
    t=now() if t is None else t
    for table in ('bms_auth_setup','bms_auth_invites','bms_auth_attempts','bms_auth_sessions'):
        c.execute('DELETE FROM '+table+' WHERE expires<=?',(t,))
    c.execute("DELETE FROM bms_auth_sessions WHERE last_seen<=?",(t-1200,))
def budget(c,bucket,limit,window=300):
    t=now()
    c.execute("DELETE FROM bms_auth_attempts WHERE expires<=?",(t,))
    row=c.execute('SELECT count FROM bms_auth_attempts WHERE bucket=?',(bucket,)).fetchone()
    if row:
        if row['count']>=limit: return False
        c.execute('UPDATE bms_auth_attempts SET count=count+1 WHERE bucket=?',(bucket,))
    else:
        if c.execute('SELECT COUNT(*) FROM bms_auth_attempts').fetchone()[0]>=2000:return False
        c.execute('INSERT INTO bms_auth_attempts VALUES(?,?,?)',(bucket,1,t+window))
    return True
def rate(c,peer,key):
    # The reverse proxy may share a peer address. Per-identity and broad peer
    # windows bound the slow KDF and password/OTP guessing without permanent lockouts.
    check(budget(c,'peer:'+digest(str(peer)),120),'Too many attempts; wait five minutes')
    check(budget(c,'subject:'+digest(str(key).lower()),8),'Too many attempts; wait five minutes')
def master(c,db_path):
    p=Path(db_path).parent/'bms-mfa.key'
    marker=c.execute("SELECT value FROM bms_auth_state WHERE key='key_digest'").fetchone()
    if not p.exists():
        check(not marker,'MFA key unavailable; contact the owner')
        try:
            fd=os.open(str(p),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as f:
                f.write(secrets.token_bytes(32));f.flush();os.fsync(f.fileno())
        except FileExistsError: pass
    check(not p.is_symlink() and p.is_file() and p.stat().st_mode & 0o077==0,'MFA key permissions invalid')
    key=p.read_bytes();check(len(key)==32,'MFA key unavailable')
    kh=hashlib.sha256(key).hexdigest()
    if marker:check(hmac.compare_digest(marker['value'],kh),'MFA key mismatch; contact owner')
    # Separate 0600 key backup; never include raw key in a database or logs.
    directory=p.parent/'backups';directory.mkdir(mode=0o700,exist_ok=True)
    backup=directory/'bms-mfa.key'
    if not backup.exists():
        try:
            fd=os.open(str(backup),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as f:f.write(key);f.flush();os.fsync(f.fileno())
        except FileExistsError:pass
    check(not backup.is_symlink() and backup.is_file() and backup.stat().st_mode & 0o077==0 and hmac.compare_digest(backup.read_bytes(),key),'MFA key backup invalid')
    if not marker:c.execute("INSERT INTO bms_auth_state VALUES('key_digest',?)",(kh,))
    return key
def seed(c,db_path,account_id):
    return hmac.digest(master(c,db_path),b'BMS TOTP v1\0'+account_id.encode(),'sha256')[:20]
def otp(secret,step):
    h=hmac.digest(secret,struct.pack('>Q',step),'sha1');offset=h[-1]&15
    return str((struct.unpack('>I',h[offset:offset+4])[0]&0x7fffffff)%1000000).zfill(6)
def verify_totp(secret,value,last,t=None):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9]{6}',value):return None
    step=(now() if t is None else t)//30
    for s in (step,step-1,step+1):
        if s>last and hmac.compare_digest(otp(secret,s),value):return s
    return None
def password_hash(password,salt):
    check(isinstance(password,str) and 1<=len(password)<=128 and len(password.encode())<=512,'Invalid password')
    return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=2**15,r=8,p=1,dklen=32,maxmem=64*1024*1024).hex()
def new_password(password):
    check(isinstance(password,str) and 14<=len(password)<=128,'Use a unique password of at least 14 characters')
    salt=secrets.token_hex(16);return salt,password_hash(password,salt)
def provision(c,db_path,d,owner_token):
    kind=d.get('kind');check(kind in ('owner','staff','provider'),'Invalid setup type')
    check(set(d)<=set(('kind identifier name code password').split()),'Invalid setup fields')
    ident=identity(d.get('identifier'));code=d.get('code')
    check(isinstance(code,str) and 32<=len(code)<=256)
    provider_id=None
    if kind=='owner':
        expected=os.environ.get('OPS_BMS_OWNER_EMAIL','').lower()
        check(expected and ident==expected and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',ident),'Owner identity is not configured')
        check(not enforced(c) and not c.execute("SELECT 1 FROM bms_accounts WHERE role='owner'").fetchone(),'Owner already enrolled')
        check(owner_token and hmac.compare_digest(code,owner_token),'Invalid owner setup credential')
        name=text(d.get('name'));mail=ident
    elif kind=='staff':
        row=c.execute('SELECT * FROM bms_auth_invites WHERE identifier=? AND token_hash=? AND expires>?',(ident,digest(code),now())).fetchone()
        check(row,'Invalid or expired setup invitation')
        name=row['name'];mail=row['email']
    else:
        check(ident.startswith('PR-'),'Provider reference required')
        row=c.execute("SELECT * FROM providers WHERE id=? AND brand='BMS' AND status IN ('active','approved') AND expiry>=date('now') AND token_hash=? AND token_expires>?",(ident,digest(code),now())).fetchone()
        check(row,'Invalid or expired provider invitation')
        provider_id=ident;mail=row['email'];name=row['contact_name'] or row['company']
    previous=c.execute('SELECT * FROM bms_accounts WHERE identifier=?',(ident,)).fetchone()
    check(not previous or (previous['enabled']==0 and previous['role']==kind and kind!='owner'),'Account already enrolled')
    salt,pw=new_password(d.get('password'))
    # Starting again invalidates the prior setup challenge. The invite remains
    # valid until confirmation, preventing lost browser sessions from consuming it.
    c.execute('DELETE FROM bms_auth_setup WHERE identifier=?',(ident,))
    aid='usr_'+secrets.token_hex(16);challenge=secrets.token_urlsafe(32)
    secret=seed(c,db_path,aid)
    c.execute('INSERT INTO bms_auth_setup VALUES(?,?,?,?,?,?,?,?,?,?)',(digest(challenge),aid,ident,name,kind,provider_id,mail,salt,pw,now()+600))
    return {'setup_token':challenge,'secret':base64.b32encode(secret).decode().rstrip('='),'identifier':ident,'expires_in':600}
def session(c,aid):
    token='bms1_'+secrets.token_urlsafe(32)
    c.execute('INSERT INTO bms_auth_sessions VALUES(?,?,?,?)',(digest(token),aid,now()+28800,now()))
    return token
def finish(c,db_path,d):
    check(set(d)=={'setup_token','otp'},'Invalid confirmation')
    token=d['setup_token'];check(isinstance(token,str) and 32<=len(token)<=128)
    p=c.execute('SELECT * FROM bms_auth_setup WHERE token_hash=? AND expires>?',(digest(token),now())).fetchone()
    check(p,'Invalid or expired setup')
    step=verify_totp(seed(c,db_path,p['account_id']),d['otp'],-1)
    check(step is not None,'Authenticator code not accepted')
    old=c.execute('SELECT * FROM bms_accounts WHERE identifier=?',(p['identifier'],)).fetchone()
    check(not old or (old['enabled']==0 and old['role']==p['role'] and p['role']!='owner'),'Account already enrolled')
    if p['role']=='owner':
        check(not enforced(c) and not c.execute("SELECT 1 FROM bms_accounts WHERE role='owner'").fetchone(),'Owner already enrolled')
    elif p['role']=='staff':
        check(c.execute('SELECT 1 FROM bms_auth_invites WHERE identifier=? AND expires>?',(p['identifier'],now())).fetchone(),'Invitation expired or revoked')
    else:
        check(c.execute("SELECT 1 FROM providers WHERE id=? AND brand='BMS' AND status IN ('active','approved') AND expiry>=date('now') AND token_hash IS NOT NULL AND token_expires>?",(p['provider_id'],now())).fetchone(),'Provider invitation expired or revoked')
    if old:c.execute('DELETE FROM bms_accounts WHERE id=?',(old['id'],))
    # FK cascade invalidates the former account's sessions and backup codes.
    c.execute('INSERT INTO bms_accounts VALUES(?,?,?,?,?,?,?,?,?,?,?)',(p['account_id'],p['identifier'],p['name'],p['role'],p['provider_id'],p['email'],p['salt'],p['password_hash'],step,1,now()))
    c.execute('DELETE FROM bms_auth_setup WHERE identifier=?',(p['identifier'],))
    c.execute('DELETE FROM bms_auth_invites WHERE identifier=?',(p['identifier'],))
    if p['provider_id']:c.execute('UPDATE providers SET token_hash=NULL,token_expires=NULL WHERE id=?',(p['provider_id'],))
    if p['role']=='owner':
        c.execute("INSERT INTO bms_auth_state VALUES('enforced','yes')")
    codes=[secrets.token_hex(16) for _ in range(10)]
    c.executemany('INSERT INTO bms_auth_recovery VALUES(?,?)',[(digest(x),p['account_id']) for x in codes])
    c.execute('INSERT INTO audit(entity,action,actor) VALUES(?,?,?)',(p['account_id'],'mfa_enrolled',p['role']+':'+p['account_id']))
    return {'token':session(c,p['account_id']),'role':p['role'],'identifier':p['identifier'],'recovery_codes':codes}
def provider_active(c,pid):
    return bool(c.execute("SELECT 1 FROM providers WHERE id=? AND brand='BMS' AND status IN ('active','approved') AND expiry>=date('now')",(pid,)).fetchone())
def provider_ready(c,pid):
    return bool(c.execute("SELECT 1 FROM bms_accounts WHERE provider_id=? AND enabled=1 AND role='provider'",(pid,)).fetchone())
def login(c,db_path,d):
    check(set(d)=={'identifier','password','otp'},'Invalid sign-in fields')
    ident=identity(d.get('identifier'));row=c.execute('SELECT * FROM bms_accounts WHERE identifier=?',(ident,)).fetchone()
    salt=row['salt'] if row else '00000000000000000000000000000000'
    hp=password_hash(d.get('password'),salt)
    check(row and row['enabled'] and hmac.compare_digest(hp,row['password_hash']))
    check(row['role']!='provider' or provider_active(c,row['provider_id']))
    code=d['otp'];step=verify_totp(seed(c,db_path,row['id']),code,row['last_totp'])
    if step is not None:
        c.execute('UPDATE bms_accounts SET last_totp=? WHERE id=?',(step,row['id']))
    else:
        check(isinstance(code,str) and re.fullmatch(r'[a-f0-9]{32}',code),'Authentication failed')
        recovery=c.execute('DELETE FROM bms_auth_recovery WHERE code_hash=? AND account_id=?',(digest(code),row['id']))
        check(recovery.rowcount==1,'Authentication failed')
    c.execute('INSERT INTO audit(entity,action,actor) VALUES(?,?,?)',(row['id'],'mfa_signin',row['role']+':'+row['id']))
    return {'token':session(c,row['id']),'role':row['role'],'identifier':row['identifier']}
def authenticate(c,token):
    if not token.startswith('bms1_') or len(token)>128:return None
    t=now()
    row=c.execute("""SELECT a.* FROM bms_auth_sessions s JOIN bms_accounts a ON a.id=s.account_id
      WHERE s.token_hash=? AND s.expires>? AND s.last_seen>? AND a.enabled=1""",(digest(token),t,t-1200)).fetchone()
    if not row or (row['role']=='provider' and not provider_active(c,row['provider_id'])):return None
    c.execute('UPDATE bms_auth_sessions SET last_seen=? WHERE token_hash=?',(t,digest(token)))
    return dict(row)
def invite_staff(c,d,actor_id):
    check(set(d)=={'email','name','verified'} and d['verified'] is True,'Verify staff identity before inviting')
    mail=email(d['email']);name=text(d['name'])
    row=c.execute('SELECT * FROM bms_accounts WHERE identifier=?',(mail,)).fetchone()
    check(not row or (row['role']=='staff' and row['enabled']==0),'Account already exists')
    check(c.execute('SELECT COUNT(*) FROM bms_auth_invites').fetchone()[0]<100,'Invitation limit reached')
    code=secrets.token_urlsafe(32)
    c.execute('DELETE FROM bms_auth_setup WHERE identifier=?',(mail,))
    c.execute('DELETE FROM bms_auth_invites WHERE identifier=?',(mail,))
    c.execute('INSERT INTO bms_auth_invites VALUES(?,?,?,?,?)',(digest(code),mail,name,mail,now()+86400))
    c.execute('INSERT INTO audit(entity,action,actor) VALUES(?,?,?)',(mail,'staff_invite_issued','owner:'+actor_id))
    return {'code':code,'identifier':mail,'expires_in':86400}
def revoke(c,d,actor_id):
    check(set(d)=={'identifier','confirmed'} and d['confirmed'] is True,'Confirm revoking individual access')
    ident=identity(d.get('identifier'));row=c.execute('SELECT * FROM bms_accounts WHERE identifier=?',(ident,)).fetchone()
    check(row and row['role']!='owner','Owner account cannot be revoked here')
    c.execute('UPDATE bms_accounts SET enabled=0 WHERE id=?',(row['id'],))
    c.execute('DELETE FROM bms_auth_sessions WHERE account_id=?',(row['id'],))
    c.execute('DELETE FROM bms_auth_recovery WHERE account_id=?',(row['id'],))
    c.execute('DELETE FROM bms_auth_setup WHERE identifier=?',(ident,))
    c.execute('DELETE FROM bms_auth_invites WHERE identifier=?',(ident,))
    if row['provider_id']:c.execute('UPDATE providers SET token_hash=NULL,token_expires=NULL WHERE id=?',(row['provider_id'],))
    c.execute('INSERT INTO audit(entity,action,actor) VALUES(?,?,?)',(row['id'],'mfa_revoked','owner:'+actor_id))
    return {'message':'Individual access revoked. Existing assignments require owner review.'}
def handle(c,db_path,path,d,peer,token,owner_token):
    check(configured(c),'Individual MFA setup is not available')
    prune(c)
    if path=='/api/auth/logout':
        if token.startswith('bms1_'):c.execute('DELETE FROM bms_auth_sessions WHERE token_hash=?',(digest(token),))
        return {'message':'Signed out'}
    if path in ('/api/auth/invite','/api/auth/revoke'):
        account=authenticate(c,token);check(account and account['role']=='owner','MFA owner access required')
        return invite_staff(c,d,account['id']) if path.endswith('/invite') else revoke(c,d,account['id'])
    rate(c,peer,d.get('identifier') or (digest(str(d.get('setup_token',''))) if path.endswith('/finish') else 'unknown'))
    if path=='/api/auth/start':return provision(c,db_path,d,owner_token)
    if path=='/api/auth/finish':return finish(c,db_path,d)
    if path=='/api/auth/login':return login(c,db_path,d)
    raise AuthError('Unknown authorization route')
