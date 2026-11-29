import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from endnote.service import Store,Settings,APIError,digest
from endnote.oauth import OAuthResource,READ,EVENTS
from endnote.server import Server
from scripts.enroll_owner import enroll_owner

class OAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.now=1800000000.
        self.settings=Settings(str(Path(self.tmp.name)/'fixture.db'),public_url='https://resource.example.invalid/endnote',mail_enabled=True)
        self.store=Store(self.settings,lambda *x:None,lambda:self.now)
        self.key='en_account_oauth_fixture';enroll_owner(self.store,'oauth@example.invalid',digest(self.key));self.store.deliver_one()
        self.config={'resource':self.settings.public_url+'/mcp','issuer':'https://issuer.example.invalid','introspection_endpoint':'https://issuer.example.invalid/introspect','client_id':'fixture-introspector','client_secret':'fixture-not-real'}
        self.claims={'active':True,'iss':self.config['issuer'],'aud':self.config['resource'],'scope':READ+' '+EVENTS,'sub':'fixture-user','exp':self.now+3600}
        self.calls=[];self.oauth=OAuthResource(self.store,self.config,self.introspect);self.store.mcp_oauth=self.oauth
        self.runs=[]
        for project in ['project-A','project-B']:
            run=self.store.create_task(self.key,{'name':project,'notify_start':False});self.store.control.register(self.key,run['id'],project);self.runs.append(run)
        self.oauth.bind(self.key,'fixture-user',[self.runs[0]['id']])
    def tearDown(self):self.tmp.cleanup()
    def introspect(self,url,body,headers):
        with self.store.db() as c:c.execute('SELECT 1')
        self.calls.append((url,body,headers));return 200,json.dumps(self.claims).encode()
    def test_metadata_issuer_audience_scope_expiry_active_and_subject(self):
        self.assertEqual(self.oauth.metadata()['resource'],self.config['resource'])
        principal=self.oauth.verify('fixture-access-token')
        self.assertEqual(self.store.control.status(principal)['runs'][0]['id'],self.runs[0]['id'])
        self.assertEqual(len(self.store.control.status(principal)['runs']),1)
        for changes in [{'active':False},{'iss':'https://foreign.invalid'},{'aud':'https://foreign.invalid'},{'scope':EVENTS},{'sub':'unknown'},{'exp':self.now},{'exp':True},{'nbf':self.now+1}]:
            original=self.claims.copy();self.claims.update(changes)
            with self.assertRaises(APIError):self.oauth.verify('fixture-access-token')
            self.claims=original
    def test_cross_project_same_owner_denied_and_no_raw_token_persisted(self):
        principal=self.oauth.verify('fixture-access-token')
        with self.assertRaises(APIError):self.store.control.status(principal,self.runs[1]['id'])
        with self.assertRaises(APIError):self.store.control.logs(principal,self.runs[1]['id'])
        with self.store.db() as c:
            grant=c.execute('SELECT * FROM oauth_grants').fetchone()
            self.assertNotIn('fixture-access-token',str(tuple(grant)))
            c.execute('DELETE FROM oauth_bindings')
        with self.assertRaises(APIError):self.store.control.status(principal)
    def test_short_grants_stop_outbound_on_restart_expiry_and_mapping_revocation(self):
        from endnote.control import EVENT
        import base64
        self.store.control.transport=lambda u,b,h:(200,json.dumps({'challenge':json.loads(b)['challenge']}).encode())
        p=self.oauth.verify('fixture-access-token')
        params={'name':EVENT,'arguments':{'run_id':self.runs[0]['id']},'delivery':{'mode':'webhook','url':'https://callback.example.invalid','secret':'whsec_'+base64.b64encode(b'x'*32).decode()}}
        self.store.control.subscribe(p,params)
        self.assertTrue(self.store.control.status(self.key,self.runs[0]['id'])['runs'][0]['dot_connected'])
        self.store.event(self.runs[0]['task_key'],self.runs[0]['id'],{'event_id':'failure','type':'failed','generation':1,'sequence':1})
        with self.store.db() as c:
            self.assertLessEqual(c.execute('SELECT expires FROM subscriptions').fetchone()[0],self.now+300)
            c.execute('DELETE FROM oauth_bindings')
        self.store.control.deliver_one()
        with self.store.db() as c:self.assertEqual(c.execute('SELECT state FROM machine_outbox').fetchone()[0],'cancelled')
        self.oauth.bind(self.key,'fixture-user',[self.runs[0]['id']]);self.oauth.verify('fixture-access-token');self.now+=301
        with self.assertRaises(APIError):self.store.control.status(p)
    def test_introspection_is_form_tls_selected_by_config_and_fail_closed(self):
        self.oauth.verify('fixture-access-token')
        url,body,headers=self.calls[-1]
        self.assertEqual(url,self.config['introspection_endpoint']);self.assertIn(b'token=fixture-access-token',body);self.assertIn(b'resource=',body);self.assertEqual(headers['Content-Type'],'application/x-www-form-urlencoded')
        self.oauth.transport=lambda *args:(302,b'{}')
        with self.assertRaises(APIError):self.oauth.verify('fixture-access-token')
        config=self.config.copy();config['introspection_endpoint']='https://untrusted.invalid/introspect'
        with self.assertRaises(ValueError):OAuthResource(self.store,config,self.introspect)
        count=len(self.calls)
        with self.assertRaises(APIError):self.oauth.verify(self.key)
        self.assertEqual(len(self.calls),count)
    def test_scope_revocation_rechecked_on_existing_grant_and_account_rotation(self):
        p=self.oauth.verify('fixture-access-token');self.claims['scope']=READ;self.oauth.verify('fixture-access-token')
        with self.store.db() as c,self.assertRaises(APIError):self.store.control.principal(c,p,scope=EVENTS)
        self.store.rotate(self.key)
        with self.assertRaises(APIError):self.store.control.status(p)
    def test_http_discovery_401_challenge_scopes_and_disabled_mcp(self):
        server=Server(('127.0.0.1',0),self.store);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();origin=f'http://127.0.0.1:{server.server_address[1]}'
        def post(token='',method='tools/list'):
            return urlopen(Request(origin+'/endnote/mcp',data=json.dumps({'jsonrpc':'2.0','id':1,'method':method}).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+token}))
        try:
            metadata=json.load(urlopen(origin+self.oauth.metadata_path));self.assertEqual(metadata,self.oauth.metadata())
            with self.assertRaises(HTTPError) as caught:post()
            self.assertEqual(caught.exception.code,401);self.assertIn(self.oauth.metadata_url,caught.exception.headers['WWW-Authenticate'])
            self.assertIn('result',json.load(post('fixture-access-token')))
            self.claims['scope']=READ
            with self.assertRaises(HTTPError) as caught:post('fixture-access-token','events/list')
            self.assertEqual(caught.exception.code,403);self.assertIn('insufficient_scope',caught.exception.headers['WWW-Authenticate'])
            self.store.mcp_oauth=None
            with self.assertRaises(HTTPError) as caught:post(self.key)
            self.assertEqual(caught.exception.code,503)
        finally:server.shutdown();server.server_close();thread.join()

if __name__=='__main__':unittest.main()
