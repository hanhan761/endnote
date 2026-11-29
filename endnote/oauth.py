"""OAuth protected resource using an operator-selected RFC 7662 provider.

No issuer, callback, OAuth client, or production credential is invented here.
The authorization server owns login, consent, PKCE and token issuance.
"""
import base64
import json
import math
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit
from .service import APIError, digest, text
from .events import public_post, destination, canonical

READ='endnote:read'
EVENTS='endnote:events'

@dataclass(frozen=True)
class OAuthPrincipal:
    grant: str

class OAuthResource:
    def __init__(self,store,config,transport=public_post):
        self.store,self.transport=store,transport
        required={'resource','issuer','introspection_endpoint','client_id','client_secret'}
        if not isinstance(config,dict) or set(config)!=required:raise ValueError('complete MCP OAuth provider configuration required')
        for field in ('resource','issuer','introspection_endpoint'):destination(config[field])
        resource=urlsplit(config['resource']);issuer=urlsplit(config['issuer']);endpoint=urlsplit(config['introspection_endpoint'])
        if resource.query or issuer.query or endpoint.netloc!=issuer.netloc:raise ValueError('invalid canonical OAuth URLs or introspection origin')
        if not resource.path.endswith('/mcp'):raise ValueError('OAuth resource must identify the exact MCP endpoint')
        if config['resource']!=store.settings.public_url.rstrip('/')+'/mcp':raise ValueError('OAuth resource differs from public service endpoint')
        for field in ('client_id','client_secret'):text(config[field],2000,field)
        if ':' in config['client_id']:raise ValueError('invalid introspection client ID')
        self.config=config.copy()
        self.metadata_path='/.well-known/oauth-protected-resource'+resource.path
        self.metadata_url=resource.scheme+'://'+resource.netloc+self.metadata_path
        with store.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS oauth_bindings(issuer TEXT NOT NULL,subject TEXT NOT NULL,owner TEXT NOT NULL REFERENCES accounts(id),account_hash TEXT NOT NULL,task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,PRIMARY KEY(issuer,subject,task));
            CREATE TABLE IF NOT EXISTS oauth_grants(id TEXT PRIMARY KEY,issuer TEXT NOT NULL,subject TEXT NOT NULL,owner TEXT NOT NULL,account_hash TEXT NOT NULL,scopes TEXT NOT NULL,expires REAL NOT NULL,active INTEGER NOT NULL DEFAULT 1);
            ''')

    def metadata(self):
        return {'resource':self.config['resource'],'authorization_servers':[self.config['issuer']],
                'scopes_supported':[READ,EVENTS],'bearer_methods_supported':['header']}

    def challenge(self,scope=READ,error=None):
        value='Bearer resource_metadata="'+self.metadata_url+'", scope="'+scope+'"'
        if error:value+=', error="'+error+'"'
        return value

    def bind(self,account_key,subject,run_ids):
        """Trusted local enrollment; no HTTP binding/registration endpoint."""
        text(subject,200,'OAuth subject')
        if not isinstance(run_ids,list) or not 1<=len(run_ids)<=200:raise APIError(400,'exact registered run list required')
        with self.store.db() as c:
            account,_=self.store.auth(c,account_key)
            if not account:raise APIError(403,'account credential required')
            for task in run_ids:
                self.store.control.principal(c,account_key,task)
                existing=c.execute('SELECT owner FROM oauth_bindings WHERE issuer=? AND subject=?',(self.config['issuer'],subject)).fetchone()
                if existing and existing[0]!=account['id']:raise APIError(409,'subject already bound to another account')
                c.execute('INSERT INTO oauth_bindings VALUES(?,?,?,?,?) ON CONFLICT(issuer,subject,task) DO UPDATE SET account_hash=excluded.account_hash',
                          (self.config['issuer'],subject,account['id'],account['key_hash'],task))
        return {'bound_runs':len(run_ids)}

    def verify(self,token):
        if not isinstance(token,str) or not 1<=len(token)<=8192 or token.startswith(('en_account_','en_task_')) or any(ord(x)<33 or ord(x)>126 for x in token):raise APIError(401,'invalid access token')
        # No JWT decoding, token passthrough or endpoint selected from token claims.
        body=urlencode({'token':token,'token_type_hint':'access_token','resource':self.config['resource']}).encode()
        credentials=(self.config['client_id']+':'+self.config['client_secret']).encode()
        try:
            status,raw=self.transport(self.config['introspection_endpoint'],body,{'Content-Type':'application/x-www-form-urlencoded','Authorization':'Basic '+base64.b64encode(credentials).decode()})
            if status!=200:raise ValueError()
            claims=json.loads(raw)
            if not isinstance(claims,dict):raise ValueError()
        except Exception:raise APIError(503,'authorization provider unavailable') from None
        gid=digest(token);now=self.store.clock()
        audiences=claims.get('aud',[])
        audiences=[audiences] if isinstance(audiences,str) else audiences
        scope=claims.get('scope','');subject=claims.get('sub');expiry=claims.get('exp');nbf=claims.get('nbf',0)
        valid=(claims.get('active') is True and claims.get('iss')==self.config['issuer'] and isinstance(audiences,list) and self.config['resource'] in audiences
               and isinstance(subject,str) and 0<len(subject)<=200 and isinstance(scope,str) and len(scope)<=4000 and READ in scope.split()
               and type(expiry) in {int,float} and math.isfinite(expiry) and expiry>now
               and type(nbf) in {int,float} and math.isfinite(nbf) and nbf<=now)
        with self.store.db() as c:
            if not valid:
                c.execute('UPDATE oauth_grants SET active=0 WHERE id=?',(gid,))
            else:
                binding=c.execute('SELECT b.owner,b.account_hash FROM oauth_bindings b JOIN accounts a ON a.id=b.owner AND a.key_hash=b.account_hash JOIN registry r ON r.task=b.task WHERE b.issuer=? AND b.subject=?',(self.config['issuer'],subject)).fetchone()
                if not binding:valid=False
                else:
                    # No raw token persistence. Grants/subscriptions expire in <=5 minutes.
                    c.execute('INSERT INTO oauth_grants VALUES(?,?,?,?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET scopes=excluded.scopes,expires=excluded.expires,active=1',
                              (gid,self.config['issuer'],subject,binding['owner'],binding['account_hash'],canonical(scope.split()),min(expiry,now+300)))
        if not valid:raise APIError(401,'invalid or unmapped access token')
        return OAuthPrincipal(gid)

def authorized(c,principal,now,task=None,scope=READ):
    row=c.execute('SELECT g.* FROM oauth_grants g JOIN accounts a ON a.id=g.owner AND a.key_hash=g.account_hash WHERE g.id=? AND g.active=1 AND g.expires>?',(principal.grant,now)).fetchone()
    if not row:raise APIError(401,'expired or revoked OAuth grant')
    if scope is not None and scope not in json.loads(row['scopes']):raise APIError(403,'insufficient OAuth scope')
    allowed=[x[0] for x in c.execute('SELECT task FROM oauth_bindings WHERE issuer=? AND subject=? AND owner=? AND account_hash=?',(row['issuer'],row['subject'],row['owner'],row['account_hash']))]
    if not allowed or task is not None and task not in allowed:raise APIError(404,'run not authorized')
    account=c.execute('SELECT * FROM accounts WHERE id=?',(row['owner'],)).fetchone()
    run=c.execute('SELECT * FROM tasks WHERE id=? AND owner=?',(task,row['owner'])).fetchone() if task else None
    if task and not run:raise APIError(404,'run not found')
    return account,run,row,allowed
