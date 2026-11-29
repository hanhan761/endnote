import base64
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from endnote.service import Store, Settings, APIError, digest
from endnote.oauth import READ, EVENTS
from endnote.oauth_builtin import BuiltinOAuth, ACCESS_SECONDS, CONSENT_SECONDS
from endnote.control import EVENT
from endnote.server import Server
from scripts.enroll_owner import enroll_owner


class BuiltinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.now = 1800000000
        self.sent = []
        self.store = Store(Settings(str(Path(self.tmp.name)/'state.db'),public_url='https://endnote.example.invalid/endnote',mail_enabled=True,signup_enabled=True),lambda *args:self.sent.append(args),lambda:self.now)
        self.key='en_account_local_fixture';enroll_owner(self.store,'owner@example.invalid',digest(self.key))
        self.config={'clients':[{'client_id':'fixture-chatgpt','redirect_uris':['https://client.example.invalid/callback']} ,{'client_id':'other-client','redirect_uris':['https://other.example.invalid/callback']}]}
        self.auth=BuiltinOAuth(self.store,self.config);self.store.mcp_oauth=self.auth
        self.runs=[]
        for name in ['allowed','not selected']:
            task=self.store.create_task(self.key,{'name':name,'notify_start':False});self.store.control.register(self.key,task['id'],'fixture');self.runs.append(task)
        self.sid,self.session=self.auth.bootstrap('')
        self.sid,_=self.auth.login(self.sid,self.session['csrf'],{'account_key':self.key},'fixture-ip')
        self.sid,self.session=self.auth.bootstrap(self.sid)
        self.verifier='v'*64
        challenge=base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b'=').decode()
        self.params={'client_id':'fixture-chatgpt','redirect_uri':self.config['clients'][0]['redirect_uris'][0],'response_type':'code','scope':READ+' '+EVENTS,'state':'fixture-state','resource':self.auth.resource,'code_challenge':challenge,'code_challenge_method':'S256'}
    def tearDown(self):self.tmp.cleanup()
    def grant(self,scopes=None):
        view=self.auth.authorization_view(self.sid,urlencode(self.params))
        result=self.auth.consent(self.sid,self.session['csrf'],{'request_id':view['request_id'],'allow':True,'run_ids':[self.runs[0]['id']],'scopes':scopes or [READ,EVENTS]})
        values=parse_qs(urlsplit(result['redirect']).query)
        self.assertEqual(values['state'],['fixture-state']);self.assertEqual(values['iss'],[self.auth.issuer])
        return values['code'][0]
    def exchange(self,code,**changes):
        data={'grant_type':'authorization_code','client_id':'fixture-chatgpt','redirect_uri':self.params['redirect_uri'],'resource':self.auth.resource,'code':code,'code_verifier':self.verifier};data.update(changes)
        headers,body,status=self.auth.token(urlencode(data));return status,json.loads(body)
    def tokens(self,scopes=None):
        status,result=self.exchange(self.grant(scopes));self.assertEqual(status,200,result);return result
    def refresh(self,token,**changes):
        data={'grant_type':'refresh_token','client_id':'fixture-chatgpt','resource':self.auth.resource,'refresh_token':token};data.update(changes)
        headers,body,status=self.auth.token(urlencode(data));return status,json.loads(body)
    def subscription(self,p,**changes):
        self.store.control.transport=lambda url,body,headers:(200,json.dumps({'challenge':json.loads(body)['challenge']}).encode())
        params={'name':EVENT,'arguments':{'run_id':self.runs[0]['id']},'delivery':{'mode':'webhook','url':'https://callback.example.invalid/events','secret':'whsec_'+base64.b64encode(b'f'*32).decode()}}
        params.update(changes);return self.store.control.subscribe(p,params)
    def test_discovery_is_exact_public_client_pkce_without_oidc_or_registration(self):
        doc=self.auth.discovery();self.assertEqual(doc['issuer'],self.auth.issuer);self.assertEqual(doc['token_endpoint_auth_methods_supported'],['none']);self.assertEqual(doc['code_challenge_methods_supported'],['S256']);self.assertNotIn('registration_endpoint',doc);self.assertNotIn('openid',doc['scopes_supported'])
    def test_empty_registry_publishes_metadata_and_denies_all_clients_and_tokens(self):
        empty=BuiltinOAuth(self.store,{'clients':[]})
        self.assertEqual(empty.discovery()['scopes_supported'],[READ,EVENTS])
        self.assertEqual(empty.metadata()['resource'],empty.resource)
        with empty.transaction(),self.assertRaises(APIError):empty.validate_request(urlencode(self.params))
        for value in ['',self.key,'en_task_fake','fabricated-token']:
            with self.assertRaises(APIError) as caught:empty.verify(value)
            self.assertEqual(caught.exception.status,401)
        headers,body,status=empty.token(urlencode({'grant_type':'authorization_code','client_id':'fixture-chatgpt','code':'fake','redirect_uri':self.params['redirect_uri'],'resource':empty.resource,'code_verifier':self.verifier}))
        self.assertEqual(status,401)
        self.assertEqual(json.loads(body)['error'],'invalid_client')
    def test_account_key_login_rotates_session_not_account_key(self):
        sid,session=self.auth.bootstrap('');new,_=self.auth.login(sid,session['csrf'],{'account_key':self.key},'ip2');self.assertNotEqual(new,sid)
        with self.auth.transaction(),self.assertRaises(APIError):self.auth.session(sid)
        with self.store.db() as c:self.assertEqual(self.store.auth(c,self.key)[0]['key_hash'],digest(self.key))
    def test_email_login_uses_existing_identity_preserves_key_and_fake_mail(self):
        sid,s=self.auth.bootstrap('');self.auth.request_login(sid,s['csrf'],'owner@example.invalid','mailip')
        with self.store.db() as c:
            mail=c.execute("SELECT body FROM notices WHERE kind='oauth-login'").fetchone()[0];code=mail.split('\n\n')[1].splitlines()[0]
        new,_=self.auth.login(sid,s['csrf'],{'email':'owner@example.invalid','code':code},'mailip')
        self.assertTrue(self.auth.bootstrap(new)[1]['authenticated'])
        with self.store.db() as c:self.assertEqual(self.store.auth(c,self.key)[0]['key_hash'],digest(self.key))
        while self.store.deliver_one():pass
        self.assertTrue(self.sent)
        with self.assertRaises(APIError):self.auth.login(new,self.auth.bootstrap(new)[1]['csrf'],{'email':'owner@example.invalid','code':code},'mailip')
    def test_email_code_is_bound_to_session_expiry_and_guest_not_merged(self):
        guest=self.store.quick_task({'email':'owner@example.invalid','name':'guest','notify_start':False},'guestip')
        sid,s=self.auth.bootstrap('');self.auth.request_login(sid,s['csrf'],'owner@example.invalid','mailip')
        with self.store.db() as c:code=c.execute("SELECT body FROM notices WHERE kind='oauth-login'").fetchone()[0].split('\n\n')[1].splitlines()[0]
        other,o=self.auth.bootstrap('')
        with self.assertRaises(APIError):self.auth.login(other,o['csrf'],{'email':'owner@example.invalid','code':code},'mailip')
        self.now+=601
        with self.assertRaises(APIError):self.auth.login(sid,s['csrf'],{'email':'owner@example.invalid','code':code},'mailip')
        view=self.auth.authorization_view(self.sid,urlencode(self.params));self.assertNotIn(guest['id'],[r['id'] for r in view['runs']])
    def test_unknown_email_does_not_create_account_or_send(self):
        sid,s=self.auth.bootstrap('');self.auth.request_login(sid,s['csrf'],'unknown@example.invalid','unknownip')
        with self.store.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM accounts').fetchone()[0],1);self.assertEqual(c.execute("SELECT count(*) FROM notices WHERE kind='oauth-login'").fetchone()[0],0)
    def test_login_and_consent_reject_csrf_and_task_keys(self):
        sid,s=self.auth.bootstrap('')
        with self.assertRaises(APIError):self.auth.login(sid,'wrong',{'account_key':self.key},'csrfip')
        with self.assertRaises(APIError):self.auth.login(sid,s['csrf'],{'account_key':self.runs[0]['task_key']},'csrfip')
        view=self.auth.authorization_view(self.sid,urlencode(self.params))
        with self.assertRaises(APIError):self.auth.consent(self.sid,'wrong',{'request_id':view['request_id'],'allow':False})
    def test_failed_login_attempts_are_persisted(self):
        sid,s=self.auth.bootstrap('')
        for _ in range(20):
            with self.assertRaises(APIError):self.auth.login(sid,s['csrf'],{'account_key':'wrong'},'bruteip')
        with self.assertRaises(APIError) as caught:self.auth.login(sid,s['csrf'],{'account_key':self.key},'bruteip')
        self.assertEqual(caught.exception.status,429)
    def test_authorization_rejects_client_redirect_resource_scope_and_pkce_attacks(self):
        for change in [{'client_id':'attacker'},{'redirect_uri':'https://client.example.invalid/callback/extra'},{'redirect_uri':'https://client.example.invalid/callback?next=evil'},{'redirect_uri':'https://evil.invalid/callback'},{'resource':'https://other.invalid/mcp'},{'scope':'shell'},{'response_type':'token'},{'code_challenge_method':'plain'},{'code_challenge':'bad'},{'state':''}]:
            p=self.params|change
            with self.assertRaises(APIError):self.auth.authorization_view(self.sid,urlencode(p))
        with self.assertRaises(APIError):self.auth.authorization_view(self.sid,urlencode(self.params)+'&client_id=attacker')
    def test_consent_explicit_run_scope_and_denial_iss(self):
        view=self.auth.authorization_view(self.sid,urlencode(self.params))
        with self.assertRaises(APIError):self.auth.consent(self.sid,self.session['csrf'],{'request_id':view['request_id'],'allow':True,'run_ids':['0'*32],'scopes':[READ]})
        result=self.auth.consent(self.sid,self.session['csrf'],{'request_id':view['request_id'],'allow':False});self.assertIn('access_denied',result['redirect']);self.assertIn('iss=',result['redirect'])
        with self.assertRaises(APIError):self.auth.consent(self.sid,self.session['csrf'],{'request_id':view['request_id'],'allow':False})
    def test_token_client_redirect_pkce_resource_binding(self):
        code=self.grant()
        for changes in [{'client_id':'other-client'},{'redirect_uri':'https://evil.invalid/callback'},{'code_verifier':'w'*64},{'resource':'https://other.invalid/mcp'},{'code_verifier':'short'},{'client_secret':'injected'}]:
            self.assertNotEqual(self.exchange(code,**changes)[0],200)
        status,tokens=self.exchange(code);self.assertEqual(status,200,tokens)
        self.assertEqual(tokens['expires_in'],ACCESS_SECONDS)
    def test_code_expiry_and_request_expiry(self):
        code=self.grant();self.now+=121;self.assertNotEqual(self.exchange(code)[0],200)
        view=self.auth.authorization_view(self.sid,urlencode(self.params));self.now+=301
        with self.assertRaises(APIError):self.auth.consent(self.sid,self.session['csrf'],{'request_id':view['request_id'],'allow':False})
    def test_code_replay_revokes_issued_family(self):
        code=self.grant();status,t=self.exchange(code);self.assertEqual(status,200);self.assertNotEqual(self.exchange(code)[0],200)
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])
    def test_concurrent_code_exchange_serializes_one_success(self):
        code=self.grant();results=[]
        threads=[threading.Thread(target=lambda:results.append(self.exchange(code)[0])) for _ in range(2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join()
        self.assertEqual(sorted(results),[200,400])
    def test_no_plaintext_tokens_keys_codes_in_database(self):
        code=self.grant();status,t=self.exchange(code)
        with self.store.db() as c:
            dump='\n'.join(c.iterdump())
        for secret in [self.key,code,t['access_token'],t['refresh_token'],self.sid]:self.assertNotIn(secret,dump)
    def test_cross_run_and_refresh_scope_escalation_denied(self):
        t=self.tokens([READ]);p=self.auth.verify(t['access_token']);self.assertEqual(len(self.store.control.status(p)['runs']),1)
        with self.assertRaises(APIError):self.store.control.status(p,self.runs[1]['id'])
        with self.assertRaises(APIError):self.subscription(p)
        self.assertNotEqual(self.refresh(t['refresh_token'],scope=READ+' '+EVENTS)[0],200)
    def test_events_only_scope_can_subscribe_but_cannot_read(self):
        from endnote.mcp import rpc
        p=self.auth.verify(self.tokens([EVENTS])['access_token'])
        self.assertIn('result',rpc(self.store.control,p,{'jsonrpc':'2.0','id':1,'method':'server/discover'}))
        self.assertIn('result',rpc(self.store.control,p,{'jsonrpc':'2.0','id':1,'method':'events/list'}))
        self.subscription(p)
        with self.assertRaises(APIError):self.store.control.status(p)
    def test_access_expiry_refresh_rotation_replay_revokes_family(self):
        t=self.tokens();self.now+=ACCESS_SECONDS+1
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])
        status,new=self.refresh(t['refresh_token']);self.assertEqual(status,200,new);self.auth.verify(new['access_token'])
        self.assertNotEqual(new['refresh_token'],t['refresh_token']);self.assertNotEqual(self.refresh(t['refresh_token'])[0],200)
        with self.assertRaises(APIError):self.auth.verify(new['access_token'])
    def test_refresh_wrong_client_does_not_revoke_valid_family(self):
        t=self.tokens();self.assertNotEqual(self.refresh(t['refresh_token'],client_id='other-client')[0],200);self.auth.verify(t['access_token']);self.assertEqual(self.refresh(t['refresh_token'])[0],200)
    def test_finite_consent_never_extended_by_refresh(self):
        t=self.tokens();self.now+=CONSENT_SECONDS-10;status,new=self.refresh(t['refresh_token']);self.assertEqual(status,200,new);self.assertEqual(new['expires_in'],10)
        self.now+=11;self.assertNotEqual(self.refresh(new['refresh_token'])[0],200)
        with self.assertRaises(APIError):self.auth.verify(new['access_token'])
    def test_restart_recovers_refresh_and_subscription_without_external_provider(self):
        t=self.tokens();p=self.auth.verify(t['access_token']);sub=self.subscription(p)
        self.auth=BuiltinOAuth(self.store,self.config);self.store.mcp_oauth=self.auth
        self.auth.verify(t['access_token']);self.assertEqual(self.refresh(t['refresh_token'])[0],200)
        with self.store.db() as c:self.assertTrue(self.store.control.subscription_access(c,c.execute('SELECT * FROM subscriptions WHERE id=?',(sub['id'],)).fetchone(),self.now))
    def test_subscription_lives_past_access_expiry_and_refresh_preserves_identity(self):
        t=self.tokens();sub=self.subscription(self.auth.verify(t['access_token']));self.now+=ACCESS_SECONDS+1
        with self.store.db() as c:self.assertTrue(self.store.control.subscription_access(c,c.execute('SELECT * FROM subscriptions').fetchone(),self.now))
        status,new=self.refresh(t['refresh_token']);self.assertEqual(status,200);renew=self.subscription(self.auth.verify(new['access_token']));self.assertEqual(sub['id'],renew['id']);self.assertGreater(renew['refreshBefore'],sub['refreshBefore'])
        with self.store.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM subscriptions').fetchone()[0],1)
    def test_subscription_null_ttl_is_finite_expiry_stops_delivery(self):
        p=self.auth.verify(self.tokens()['access_token']);self.subscription(p,ttlMs=None)
        self.store.event(self.runs[0]['task_key'],self.runs[0]['id'],{'event_id':'failure','type':'failed','generation':1,'sequence':1});self.now+=3601;self.store.control.deliver_one()
        with self.store.db() as c:self.assertEqual(c.execute('SELECT state FROM machine_outbox').fetchone()[0],'cancelled')
    def test_revoke_stops_pending_events_independently_of_mail(self):
        t=self.tokens();self.subscription(self.auth.verify(t['access_token']))
        self.store.event(self.runs[0]['task_key'],self.runs[0]['id'],{'event_id':'failure','type':'failed','generation':1,'sequence':1})
        headers,body,status=self.auth.revoke(urlencode({'client_id':'fixture-chatgpt','token':t['refresh_token'],'token_type_hint':'refresh_token'}));self.assertEqual(status,200)
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])
        with self.store.db() as c:self.assertEqual(c.execute('SELECT active FROM subscriptions').fetchone()[0],0);self.assertEqual(c.execute('SELECT state FROM machine_outbox').fetchone()[0],'cancelled');self.assertEqual(c.execute("SELECT count(*) FROM notices WHERE task=?",(self.runs[0]['id'],)).fetchone()[0],1)
        self.assertEqual(self.auth.revoke(urlencode({'client_id':'fixture-chatgpt','token':'unknown'}))[2],200)
    def test_account_rotation_and_binding_removal_stop_authorization(self):
        t=self.tokens();p=self.auth.verify(t['access_token']);self.subscription(p)
        with self.store.db() as c:c.execute('DELETE FROM oauth_bindings WHERE subject=?',(p.grant,))
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])
        t=self.tokens();self.store.rotate(self.key)
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])
    def test_http_discovery_form_token_origin_csrf_and_no_account_key_mcp(self):
        server=Server(('127.0.0.1',0),self.store);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();base='http://127.0.0.1:'+str(server.server_address[1])
        try:
            self.assertEqual(json.load(urlopen(base+self.auth.discovery_path))['issuer'],self.auth.issuer)
            session=json.load(urlopen(base+'/endnote/oauth/session'));self.assertIn('csrf',session)
            with self.assertRaises(HTTPError) as caught:urlopen(Request(base+'/endnote/oauth/login',data=b'{}',headers={'Content-Type':'application/json'}))
            self.assertEqual(caught.exception.code,403)
            code=self.grant();form=urlencode({'grant_type':'authorization_code','client_id':'fixture-chatgpt','redirect_uri':self.params['redirect_uri'],'code':code,'code_verifier':self.verifier,'resource':self.auth.resource}).encode()
            response=urlopen(Request(base+'/endnote/oauth/token',data=form,headers={'Content-Type':'application/x-www-form-urlencoded'}));self.assertEqual(response.status,200);self.assertEqual(response.headers['Cache-Control'],'no-store')
            with self.assertRaises(HTTPError) as caught:urlopen(Request(base+'/endnote/mcp',data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',headers={'Content-Type':'application/json','Authorization':'Bearer '+self.key}))
            self.assertEqual(caught.exception.code,401)
        finally:server.shutdown();server.server_close();thread.join()

    def test_owner_revoke_requires_account_ownership_and_csrf(self):
        t=self.tokens();grant=self.auth.owner_grants(self.key)['grants'][0]
        with self.assertRaises(APIError):self.auth.owner_revoke(self.key,'wrong',grant['id'])
        other='en_account_other_fixture';enroll_owner(self.store,'other@example.invalid',digest(other))
        with self.assertRaises(APIError):self.auth.owner_revoke(other,self.store.control.csrf(other),grant['id'])
        self.auth.owner_revoke(self.key,self.store.control.csrf(self.key),grant['id'])
        self.assertFalse(self.auth.owner_grants(self.key)['grants'][0]['active'])
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])

    def test_removed_client_stops_existing_subscription(self):
        t=self.tokens();self.subscription(self.auth.verify(t['access_token']))
        self.auth.clients.pop('fixture-chatgpt')
        with self.store.db() as c:self.assertFalse(self.store.control.subscription_access(c,c.execute('SELECT * FROM subscriptions').fetchone(),self.now))
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])

    def test_duplicate_token_and_revoke_forms_are_standard_errors(self):
        body='client_id=fixture-chatgpt&client_id=other-client'
        for method in [self.auth.token,self.auth.revoke]:
            headers,result,status=method(body);self.assertEqual(status,400);self.assertEqual(json.loads(result)['error'],'invalid_request')

    def test_concurrent_refresh_serializes_and_replay_blocks_family(self):
        t=self.tokens();results=[]
        threads=[threading.Thread(target=lambda:results.append(self.refresh(t['refresh_token'])[0])) for _ in range(2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join()
        self.assertEqual(sorted(results),[200,400])
        with self.assertRaises(APIError):self.auth.verify(t['access_token'])

    def test_subscription_requested_lifetime_and_consent_end_are_both_bounded(self):
        t=self.tokens();p=self.auth.verify(t['access_token']);self.subscription(p,ttlMs=120000)
        with self.store.db() as c:self.assertEqual(c.execute('SELECT expires FROM subscriptions').fetchone()[0],self.now+120)
        self.now+=CONSENT_SECONDS-30;status,new=self.refresh(t['refresh_token']);self.assertEqual(status,200)
        self.subscription(self.auth.verify(new['access_token']),ttlMs=86400000)
        with self.store.db() as c:self.assertEqual(c.execute('SELECT expires FROM subscriptions').fetchone()[0],self.now+30)


if __name__=='__main__':unittest.main()
