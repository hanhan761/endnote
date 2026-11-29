"""Local OAuth authorization server; OAuthlib owns the wire protocol and PKCE.

Public clients are preconfigured with exact redirects. No URL fetches, implicit,
password or machine grants, OIDC claims, or public client registration are exposed.
All protocol callbacks share one serialized SQLite transaction per operation.
"""
import contextlib
import hmac
import json
import logging
import re
import secrets
import threading
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit, parse_qsl
from .service import APIError, digest, email
from .oauth import OAuthResource, OAuthPrincipal, READ, EVENTS, authorized

SESSION_SECONDS = 900
CODE_SECONDS = 120
ACCESS_SECONDS = 900
CONSENT_SECONDS = 30 * 86400


def protocol():
    # Immutable releases include this pinned dependency, built locally.
    import sys
    from pathlib import Path
    vendor=Path(__file__).with_name('_vendor')
    if vendor.is_dir() and str(vendor) not in sys.path:sys.path.insert(0,str(vendor))
    import oauthlib
    if oauthlib.__version__ != '3.3.1':
        raise RuntimeError('OAuthlib 3.3.1 required')
    from oauthlib.oauth2 import Server, RequestValidator
    return Server, RequestValidator


def fields(raw):
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=30)
    except (ValueError, TypeError):
        raise APIError(400, 'invalid OAuth form') from None
    if len({k for k, v in pairs}) != len(pairs):
        raise APIError(400, 'duplicate OAuth parameter')
    return dict(pairs)


class BuiltinOAuth(OAuthResource):
    def __init__(self, store, config):
        self.store = store
        self.resource = store.settings.public_url.rstrip('/') + '/mcp'
        self.issuer = store.settings.public_url.rstrip('/')
        u = urlsplit(self.issuer)
        if u.scheme != 'https' or not u.netloc or u.query or u.fragment or u.username:
            raise ValueError('canonical HTTPS public_url required')
        # Empty registration publishes discovery while every client is denied.
        # Never register a placeholder redirect merely to enable metadata.
        if not isinstance(config, dict) or set(config) != {'clients'} or not isinstance(config['clients'], list) or not 0 <= len(config['clients']) <= 10:
            raise ValueError('explicit public OAuth clients required')
        self.clients = {}
        for item in config['clients']:
            if not isinstance(item, dict) or set(item) != {'client_id', 'redirect_uris'}:
                raise ValueError('exact client_id and redirect_uris required')
            cid, redirects = item['client_id'], item['redirect_uris']
            if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9._:/-]{1,512}', cid) or cid in self.clients:
                raise ValueError('invalid or duplicate client ID')
            if not isinstance(redirects, list) or not 1 <= len(redirects) <= 5 or len(set(redirects)) != len(redirects):
                raise ValueError('exact redirects required')
            for redirect in redirects:
                if not isinstance(redirect, str) or len(redirect) > 2048 or any(ord(x) <= 32 for x in redirect):
                    raise ValueError('invalid redirect')
                r = urlsplit(redirect)
                if r.scheme != 'https' or not r.netloc or r.username or r.fragment:
                    raise ValueError('HTTPS redirect without fragment required')
            self.clients[cid] = redirects
        self.config = {'resource': self.resource, 'issuer': self.issuer}
        # OAuthlib debug messages contain protocol secrets. Never propagate them.
        logger=logging.getLogger('oauthlib');logger.setLevel(logging.CRITICAL);logger.propagate=False
        logger.addHandler(logging.NullHandler())
        self.metadata_path = '/.well-known/oauth-protected-resource' + u.path + '/mcp'
        self.metadata_url = u.scheme + '://' + u.netloc + self.metadata_path
        self.discovery_path = '/.well-known/oauth-authorization-server' + u.path
        self.local = threading.local()
        with store.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS oauth_bindings(issuer TEXT NOT NULL,subject TEXT NOT NULL,owner TEXT NOT NULL REFERENCES accounts(id),account_hash TEXT NOT NULL,task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,PRIMARY KEY(issuer,subject,task));
            CREATE TABLE IF NOT EXISTS oauth_grants(id TEXT PRIMARY KEY,issuer TEXT NOT NULL,subject TEXT NOT NULL,owner TEXT NOT NULL,account_hash TEXT NOT NULL,scopes TEXT NOT NULL,expires REAL NOT NULL,active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS oauth_sessions(id TEXT PRIMARY KEY,csrf TEXT NOT NULL,owner TEXT,account_hash TEXT,expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS oauth_logins(email TEXT PRIMARY KEY,code_hash TEXT NOT NULL,session TEXT NOT NULL,expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS oauth_requests(id TEXT PRIMARY KEY,session TEXT NOT NULL,uri TEXT NOT NULL,expires REAL NOT NULL,used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS oauth_consents(id TEXT PRIMARY KEY,client TEXT NOT NULL,resource TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS oauth_codes(id TEXT PRIMARY KEY,consent TEXT NOT NULL,redirect TEXT NOT NULL,challenge TEXT NOT NULL,expires REAL NOT NULL,used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS oauth_tokens(id TEXT PRIMARY KEY,consent TEXT NOT NULL,kind TEXT NOT NULL,expires REAL NOT NULL,used INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS oauth_token_consent ON oauth_tokens(consent);
            ''')
        Server, Base = protocol()
        self.validator = validator_type(Base)(self)
        self.engine = Server(self.validator, token_expires_in=ACCESS_SECONDS,
                             token_generator=lambda request: secrets.token_urlsafe(48),
                             refresh_token_generator=lambda request: secrets.token_urlsafe(48))

    @contextlib.contextmanager
    def transaction(self):
        with self.store.db() as c:
            self.local.c = c
            try:
                yield c
            finally:
                del self.local.c

    def discovery(self):
        return {'issuer': self.issuer, 'authorization_endpoint': self.issuer + '/oauth/authorize',
                'token_endpoint': self.issuer + '/oauth/token', 'revocation_endpoint': self.issuer + '/oauth/revoke',
                'response_types_supported': ['code'], 'grant_types_supported': ['authorization_code', 'refresh_token'],
                'token_endpoint_auth_methods_supported': ['none'], 'revocation_endpoint_auth_methods_supported': ['none'],
                'code_challenge_methods_supported': ['S256'], 'scopes_supported': [READ, EVENTS],
                'authorization_response_iss_parameter_supported': True,
                'client_id_metadata_document_supported': False}

    def session(self, sid, csrf=None, owner=False):
        c = self.local.c
        row = c.execute('SELECT * FROM oauth_sessions WHERE id=? AND expires>?', (digest(sid), self.store.clock())).fetchone()
        if not row or csrf is not None and (not isinstance(csrf, str) or not hmac.compare_digest(row['csrf'], csrf)):
            raise APIError(403, 'expired session or invalid CSRF')
        if owner:
            account = c.execute('SELECT * FROM accounts WHERE id=? AND key_hash=?', (row['owner'], row['account_hash'])).fetchone()
            if not account:
                raise APIError(401, 'Endnote authentication required')
        return row

    def bootstrap(self, sid):
        with self.transaction() as c:
            now=self.store.clock()
            c.execute('DELETE FROM oauth_sessions WHERE expires<=?',(now,))
            c.execute('DELETE FROM oauth_requests WHERE expires<=?',(now,))
            c.execute('DELETE FROM oauth_logins WHERE expires<=?',(now,))
            try:
                row = self.session(sid)
            except APIError:
                sid = secrets.token_urlsafe(32)
                c.execute('INSERT INTO oauth_sessions VALUES(?,?,NULL,NULL,?)', (digest(sid), secrets.token_urlsafe(32), self.store.clock() + SESSION_SECONDS))
                row = self.session(sid)
            return sid, {'csrf': row['csrf'], 'authenticated': bool(row['owner']), 'session_seconds': SESSION_SECONDS}

    def login(self, sid, csrf, data, ip):
        # Persist attempt counts even when credential validation rolls back.
        with self.store.db() as c:self.store.limit(c, 'oauth-login:' + digest(ip), 20, 3600)
        with self.transaction() as c:
            row = self.session(sid, csrf)
            if data.get('account_key'):
                account, _ = self.store.auth(c, data['account_key'])
                if not account:
                    raise APIError(403, 'account key required; task keys cannot authorize MCP')
            else:
                address = email(data.get('email'))
                code = data.get('code')
                challenge = c.execute('SELECT * FROM oauth_logins WHERE email=? AND session=?', (address, row['id'])).fetchone()
                if not isinstance(code, str) or not challenge or challenge['expires'] <= self.store.clock() or not hmac.compare_digest(challenge['code_hash'], digest(code)):
                    raise APIError(400, 'invalid or expired login code')
                account = c.execute('SELECT * FROM accounts WHERE email=?', (address,)).fetchone()
                if not account:
                    raise APIError(403, 'existing verified Endnote account required')
                c.execute('DELETE FROM oauth_logins WHERE email=?', (address,))
            # Rotate the browser session at login; never rotate the account key.
            new_sid = secrets.token_urlsafe(32)
            c.execute('DELETE FROM oauth_sessions WHERE id=?', (row['id'],))
            c.execute('INSERT INTO oauth_sessions VALUES(?,?,?,?,?)', (digest(new_sid), secrets.token_urlsafe(32), account['id'], account['key_hash'], self.store.clock() + SESSION_SECONDS))
            return new_sid, {'ok': True}

    def request_login(self, sid, csrf, address, ip):
        address = email(address)
        if not self.store.settings.mail_enabled:
            raise APIError(503, 'email login unavailable; use existing account key')
        with self.transaction() as c:
            row = self.session(sid, csrf)
            self.store.limit(c, 'oauth-mail-ip:' + digest(ip), 5, 3600)
            self.store.limit(c, 'oauth-mail:' + digest(address), 3, 3600)
            self.store.limit(c, 'verify-global', self.store.settings.verification_per_day)
            account = c.execute('SELECT * FROM accounts WHERE email=?', (address,)).fetchone()
            # Do not reveal membership, create accounts, or merge guest tasks by email.
            if account and not self.store.blocked(c, address):
                code = secrets.token_urlsafe(32)
                expires = min(row['expires'], self.store.clock() + 600)
                c.execute('INSERT INTO oauth_logins VALUES(?,?,?,?) ON CONFLICT(email) DO UPDATE SET code_hash=excluded.code_hash,session=excluded.session,expires=excluded.expires', (address, digest(code), row['id'], expires))
                c.execute("UPDATE notices SET state='cancelled',body='' WHERE recipient=? AND kind='oauth-login' AND state='pending'", (address,))
                self.store.queue(c, account['id'], None, address, '[endnote] 授权登录验证码', '仅用于你发起的 Endnote 授权登录，10 分钟内有效。不会更换账户 key。\n\n' + code, 'oauth-login', expires=expires)
        return {'ok': True, 'message': '若已有可用 Endnote 账户，将收到验证码；也可使用现有账户 key。'}

    def validate_request(self, query):
        data = fields(query)
        if data.get('resource') != self.resource:
            raise APIError(400, 'invalid_target')
        if data.get('response_type') != 'code' or data.get('code_challenge_method') != 'S256' or not re.fullmatch(r'[A-Za-z0-9_-]{43}', data.get('code_challenge', '')):
            raise APIError(400, 'authorization code with S256 required')
        if not data.get('redirect_uri') or not data.get('state') or len(data['state']) > 1024:
            raise APIError(400, 'exact redirect and state required')
        from oauthlib.oauth2 import OAuth2Error
        uri = self.issuer + '/oauth/authorize?' + query
        try:
            self.engine.validate_authorization_request(uri)
        except OAuth2Error:
            raise APIError(400, 'invalid OAuth authorization request') from None
        return uri, data

    def authorization_view(self, sid, query):
        with self.transaction() as c:
            session = self.session(sid, owner=True)
            uri, data = self.validate_request(query)
            self.store.limit(c, 'oauth-auth:' + session['owner'], 60, 3600)
            rid = secrets.token_urlsafe(32)
            c.execute('INSERT INTO oauth_requests VALUES(?,?,?,?,0)', (digest(rid), session['id'], uri, min(session['expires'], self.store.clock() + 300)))
            runs = [dict(x) for x in c.execute('SELECT t.id,t.name,r.project FROM tasks t JOIN registry r ON r.task=t.id WHERE t.owner=? ORDER BY t.created DESC LIMIT 200', (session['owner'],))]
            return {'request_id': rid, 'client_id': data['client_id'], 'redirect_uri': data['redirect_uri'], 'scopes': data['scope'].split(), 'runs': runs, 'consent_days': 30}

    def consent(self, sid, csrf, data):
        if not isinstance(data.get('request_id'),str) or len(data['request_id'])>128:
            raise APIError(400,'invalid authorization request ID')
        with self.transaction() as c:
            session = self.session(sid, csrf, owner=True)
            req = c.execute('SELECT * FROM oauth_requests WHERE id=? AND session=? AND used=0 AND expires>?', (digest(data.get('request_id', '')), session['id'], self.store.clock())).fetchone()
            if not req:
                raise APIError(409, 'authorization request expired or already completed')
            uri, params = self.validate_request(urlsplit(req['uri']).query)
            c.execute('UPDATE oauth_requests SET used=1 WHERE id=?', (req['id'],))
            if data.get('allow') is False:
                return {'redirect': params['redirect_uri'] + ('&' if '?' in params['redirect_uri'] else '?') + urlencode({'error': 'access_denied', 'state': params['state'], 'iss': self.issuer})}
            runs, scopes = data.get('run_ids'), data.get('scopes')
            if data.get('allow') is not True or not isinstance(runs, list) or not 1 <= len(runs) <= 200 or not all(isinstance(x,str) for x in runs) or len(set(runs)) != len(runs):
                raise APIError(400, 'select exact registered runs')
            if not isinstance(scopes, list) or not scopes or not all(isinstance(x,str) for x in scopes) or not set(scopes).issubset(params['scope'].split()) or len(set(scopes)) != len(scopes):
                raise APIError(400, 'select requested read/events permissions')
            for task in runs:
                if not isinstance(task, str) or not c.execute('SELECT 1 FROM tasks t JOIN registry r ON r.task=t.id WHERE t.id=? AND t.owner=?', (task, session['owner'])).fetchone():
                    raise APIError(403, 'run is not owned and registered')
            family = secrets.token_hex(32)
            c.execute('INSERT INTO oauth_consents VALUES(?,?,?)', (family, params['client_id'], self.resource))
            c.execute('INSERT INTO oauth_grants VALUES(?,?,?,?,?,?,?,1)', (family, self.issuer, family, session['owner'], session['account_hash'], json.dumps(scopes), self.store.clock() + CONSENT_SECONDS))
            for task in runs:
                c.execute('INSERT INTO oauth_bindings VALUES(?,?,?,?,?)', (self.issuer, family, session['owner'], session['account_hash'], task))
            headers, body, status = self.engine.create_authorization_response(uri, scopes=scopes, credentials={'user': session['owner'], 'consent': family})
            if status != 302 or 'Location' not in headers:
                raise APIError(400, 'authorization failed')
            redirect = headers['Location'] + ('&' if '?' in headers['Location'] else '?') + urlencode({'iss': self.issuer})
            return {'redirect': redirect}

    def active(self, c, family):
        row = c.execute('SELECT g.*,k.client,k.resource FROM oauth_grants g JOIN oauth_consents k ON k.id=g.id JOIN accounts a ON a.id=g.owner AND a.key_hash=g.account_hash WHERE g.id=? AND g.issuer=? AND g.active=1 AND g.expires>?', (family, self.issuer, self.store.clock())).fetchone()
        if not row or row['client'] not in self.clients or row['resource'] != self.resource:
            return None
        if not c.execute('SELECT 1 FROM oauth_bindings b JOIN registry r ON r.task=b.task WHERE b.subject=? AND b.issuer=?', (family, self.issuer)).fetchone():
            return None
        return row

    def stop(self, c, family):
        c.execute('UPDATE oauth_grants SET active=0 WHERE id=? AND issuer=?', (family, self.issuer))
        c.execute("UPDATE subscriptions SET active=0 WHERE credential=? AND auth_kind='oauth'", (family,))
        c.execute("UPDATE machine_outbox SET state='cancelled' WHERE state='pending' AND subscription IN (SELECT id FROM subscriptions WHERE credential=? AND auth_kind='oauth')", (family,))

    def token(self, body):
        try:data = fields(body)
        except APIError:return {},json.dumps({'error':'invalid_request'}),400
        if data.get('grant_type') not in {'authorization_code', 'refresh_token'}:
            return {}, json.dumps({'error': 'unsupported_grant_type'}), 400
        if data.get('resource') != self.resource:
            return {}, json.dumps({'error': 'invalid_target'}), 400
        if data.get('grant_type') == 'authorization_code' and (not data.get('redirect_uri') or not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}', data.get('code_verifier', ''))):
            return {}, json.dumps({'error': 'invalid_request'}), 400
        with self.transaction():
            return self.engine.create_token_response(self.issuer + '/oauth/token', body=body, headers={'Content-Type': 'application/x-www-form-urlencoded'})

    def revoke(self, body):
        try:fields(body)
        except APIError:return {},json.dumps({'error':'invalid_request'}),400
        with self.transaction():
            return self.engine.create_revocation_response(self.issuer + '/oauth/revoke', body=body, headers={'Content-Type': 'application/x-www-form-urlencoded'})

    def verify(self, token):
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{64}', token):
            raise APIError(401, 'invalid access token')
        with self.transaction() as c:
            row = c.execute("SELECT * FROM oauth_tokens WHERE id=? AND kind='access' AND used=0 AND expires>?", (digest(token), self.store.clock())).fetchone()
            if not row or not self.active(c, row['consent']):
                raise APIError(401, 'expired or revoked access token')
            return OAuthPrincipal(row['consent'])

    def owner_grants(self,key):
        with self.store.db() as c:
            account,_=self.store.auth(c,key)
            if not account:raise APIError(403,'account credential required')
            return {'grants':[{'id':row['id'],'client_id':row['client'],'scopes':json.loads(row['scopes']),'expires':row['expires'],'active':bool(self.active(c,row['id'])),'run_ids':[x[0] for x in c.execute('SELECT task FROM oauth_bindings WHERE issuer=? AND subject=?',(self.issuer,row['id']))]} for row in c.execute('SELECT g.*,k.client FROM oauth_grants g JOIN oauth_consents k ON k.id=g.id WHERE g.owner=? AND g.issuer=? ORDER BY g.expires DESC LIMIT 100',(account['id'],self.issuer))]}

    def owner_revoke(self,key,csrf,family):
        if not isinstance(family,str) or not re.fullmatch(r'[a-f0-9]{64}',family):
            raise APIError(400,'invalid authorization ID')
        if not isinstance(csrf,str) or not hmac.compare_digest(csrf,self.store.control.csrf(key)):
            raise APIError(403,'invalid CSRF token')
        with self.store.db() as c:
            account,_=self.store.auth(c,key)
            if not account or not c.execute('SELECT 1 FROM oauth_grants WHERE id=? AND owner=? AND issuer=?',(family,account['id'],self.issuer)).fetchone():
                raise APIError(404,'authorization not found')
            self.stop(c,family)
        return {'ok':True}


def validator_type(Base):
    class Validator(Base):
        def __init__(self, auth):
            self.auth = auth
        @property
        def c(self):
            return self.auth.local.c
        def validate_client_id(self, client_id, request, *args, **kwargs):
            return client_id in self.auth.clients
        def client_authentication_required(self, request, *args, **kwargs):
            return False
        def authenticate_client_id(self, client_id, request, *args, **kwargs):
            if not self.validate_client_id(client_id, request) or request.client_secret or request.headers.get('Authorization'):
                return False
            request.client = SimpleNamespace(client_id=client_id)
            return True
        def get_default_redirect_uri(self, client_id, request, *args, **kwargs):
            return None
        def validate_redirect_uri(self, client_id, redirect_uri, request, *args, **kwargs):
            return redirect_uri in self.auth.clients.get(client_id, [])
        def validate_response_type(self, client_id, response_type, client, request, *args, **kwargs):
            return response_type == 'code'
        def validate_grant_type(self, client_id, grant_type, client, request, *args, **kwargs):
            return grant_type in {'authorization_code', 'refresh_token'}
        def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
            return bool(scopes) and set(scopes).issubset({READ, EVENTS})
        def get_default_scopes(self, client_id, request, *args, **kwargs):
            return []
        def is_pkce_required(self, client_id, request):
            return True
        def save_authorization_code(self, client_id, code, request, *args, **kwargs):
            self.c.execute('INSERT INTO oauth_codes VALUES(?,?,?,?,?,0)', (digest(code['code']), request.consent, request.redirect_uri, request.code_challenge, self.auth.store.clock() + CODE_SECONDS))
        def validate_code(self, client_id, code, client, request, *args, **kwargs):
            row = self.c.execute('SELECT x.*,k.client FROM oauth_codes x JOIN oauth_consents k ON k.id=x.consent WHERE x.id=?', (digest(code),)).fetchone()
            if not row or row['client'] != client_id:
                return False
            if row['used']:
                self.auth.stop(self.c, row['consent'])
                return False
            grant = self.auth.active(self.c, row['consent'])
            if row['expires'] <= self.auth.store.clock() or not grant:
                return False
            request.user, request.scopes, request.consent = grant['owner'], json.loads(grant['scopes']), grant['id']
            return True
        def get_code_challenge(self, code, request):
            return self.c.execute('SELECT challenge FROM oauth_codes WHERE id=?', (digest(code),)).fetchone()[0]
        def get_code_challenge_method(self, code, request):
            return 'S256'
        def confirm_redirect_uri(self, client_id, code, redirect_uri, client, request, *args, **kwargs):
            return self.validate_redirect_uri(client_id, redirect_uri, request) and self.c.execute('SELECT redirect FROM oauth_codes WHERE id=?', (digest(code),)).fetchone()[0] == redirect_uri
        def invalidate_authorization_code(self, client_id, code, request, *args, **kwargs):
            self.c.execute('UPDATE oauth_codes SET used=1 WHERE id=?', (digest(code),))
        def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
            row = self.c.execute("SELECT t.*,k.client FROM oauth_tokens t JOIN oauth_consents k ON k.id=t.consent WHERE t.id=? AND t.kind='refresh'", (digest(refresh_token),)).fetchone()
            if not row or row['client'] != client.client_id:
                return False
            if row['used']:
                self.auth.stop(self.c, row['consent'])
                return False
            grant = self.auth.active(self.c, row['consent'])
            if row['expires'] <= self.auth.store.clock() or not grant:
                return False
            if request.scope and set(request.scope.split()) != set(json.loads(grant['scopes'])):
                return False
            request.user, request.consent = grant['owner'], grant['id']
            return True
        def get_original_scopes(self, refresh_token, request, *args, **kwargs):
            return json.loads(self.auth.active(self.c, request.consent)['scopes'])
        def rotate_refresh_token(self, request):
            return True
        def save_bearer_token(self, token, request, *args, **kwargs):
            grant = self.auth.active(self.c, request.consent)
            if request.refresh_token:
                self.c.execute("UPDATE oauth_tokens SET used=1 WHERE id=? AND kind='refresh'", (digest(request.refresh_token),))
            for kind, key, expires in [('access', 'access_token', min(grant['expires'], self.auth.store.clock() + ACCESS_SECONDS)), ('refresh', 'refresh_token', grant['expires'])]:
                if token.get(key):
                    self.c.execute('INSERT INTO oauth_tokens VALUES(?,?,?,?,0)', (digest(token[key]), request.consent, kind, expires))
            token['expires_in'] = int(min(ACCESS_SECONDS, grant['expires'] - self.auth.store.clock()))
        def revoke_token(self, token, token_type_hint, request, *args, **kwargs):
            row = self.c.execute('SELECT t.consent,k.client FROM oauth_tokens t JOIN oauth_consents k ON k.id=t.consent WHERE t.id=?', (digest(token),)).fetchone()
            if row and row['client'] == request.client_id:
                self.auth.stop(self.c, row['consent'])
    return Validator
