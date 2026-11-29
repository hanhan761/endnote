import base64
import concurrent.futures
import hashlib
import hmac
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from endnote.service import Store, Settings, APIError, digest
from endnote.control import VERSION, EVENT, redact
from endnote.events import canonical, headers, verify_signature, public_post
from endnote.mcp import rpc
from scripts.enroll_owner import enroll_owner

class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.now=1800000000.;self.sent=[];self.posts=[]
        self.settings=Settings(str(Path(self.tmp.name)/'fixture.db'),mail_enabled=True)
        self.store=Store(self.settings,lambda *x:self.sent.append(x),lambda:self.now)
        self.key='en_account_fixture_only';enroll_owner(self.store,'fixture@example.invalid',digest(self.key))
        self.store.deliver_one();self.control=self.store.control;self.control.transport=self.transport
        self.manifest={'version':VERSION,'code_hash':digest('code-fixture'),'config_hash':digest('config-fixture'),'checkpoint_hash':digest('checkpoint-fixture'),'checkpoint_complete':True,'process_state':'absent','generation':2}
        self.task=self.store.create_task(self.key,{'name':'Fixture seed42','notify_start':False})
        self.control.register(self.key,self.task['id'],'Fixture project',self.manifest,3)
        self.secret='whsec_'+base64.b64encode(b'x'*32).decode();self.response=202
        self.params={'name':EVENT,'arguments':{'run_id':self.task['id']},'delivery':{'mode':'webhook','url':'https://callback.example.invalid/events','secret':self.secret}}
    def tearDown(self):self.tmp.cleanup()
    def transport(self,url,body,signed):
        # Injected callback: zero outbound network and asserts no writer transaction held.
        with self.store.db() as c:c.execute('SELECT 1')
        self.assertTrue(verify_signature(self.secret,signed,body,self.now))
        data=json.loads(body);self.posts.append((data,signed))
        if data.get('type')=='verification':return 200,canonical({'challenge':data['challenge']}).encode()
        return self.response,b'{}'
    def subscribe(self):return self.control.subscribe(self.key,self.params)
    def fail(self,event_id='failure',sequence=1):
        return self.store.event(self.task['task_key'],self.task['id'],{'event_id':event_id,'type':'failed','generation':2,'sequence':sequence})
    def incident(self):
        with self.store.db() as c:return dict(c.execute('SELECT * FROM incidents').fetchone())
    def proof(self,aid,**extra):return {'version':VERSION,'manifest_hash':digest(canonical(self.manifest)),'lease_until':self.now+60,'lock_owner':aid,'process_state':'absent','checkpoint_hash':digest('checkpoint-fixture'),**extra}
    def ready_action(self):
        self.subscribe();self.fail();self.store.deliver_one();self.control.deliver_one()
        return self.control.plan(self.key,self.incident()['id'],'checkpoint_resume')['id']
    def test_atomic_shared_id_and_duplicate_generation_sequence(self):
        self.subscribe();self.fail();self.fail()
        with self.store.db() as c:
            inc=c.execute('SELECT * FROM incidents').fetchall();mail=c.execute("SELECT id FROM notices WHERE kind='failed'").fetchone();out=c.execute('SELECT * FROM machine_outbox').fetchall()
            self.assertEqual(len(inc),1);self.assertEqual(len(out),1);self.assertEqual(inc[0]['id'],mail[0]);self.assertEqual(json.loads(out[0]['body'])['eventId'],mail[0])
        self.assertEqual(self.control.status(self.key)['runs'][0]['incidents'][0]['dot'][0]['state'],'pending')
    def test_out_of_order_and_old_generation(self):
        self.store.event(self.task['task_key'],self.task['id'],{'event_id':'new','type':'heartbeat','generation':2,'sequence':5})
        result=self.store.event(self.task['task_key'],self.task['id'],{'event_id':'old','type':'failed','generation':2,'sequence':4})
        self.assertTrue(result['ignored']);self.assertEqual(self.store.task_detail(self.key,self.task['id'])['status'],'running')
        with self.assertRaises(APIError):self.store.event(self.task['task_key'],self.task['id'],{'event_id':'generation','type':'failed','generation':1,'sequence':7})
        with self.assertRaises(APIError):self.store.event(self.task['task_key'],self.task['id'],{'event_id':'missing','type':'heartbeat'})
    def test_transaction_rollback_does_not_leave_machine_event(self):
        self.subscribe()
        original=self.control.incident
        def failing(*args):original(*args);raise RuntimeError('fixture rollback')
        with patch.object(self.control,'incident',failing),self.assertRaises(RuntimeError):self.fail()
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM machine_outbox').fetchone()[0],0)
            self.assertEqual(c.execute("SELECT count(*) FROM notices WHERE kind='failed'").fetchone()[0],0)
            self.assertEqual(c.execute('SELECT status FROM tasks WHERE id=?',(self.task['id'],)).fetchone()[0],'running')
    def test_full_mail_queue_deferred_preserves_id(self):
        self.subscribe()
        original=self.store.queue
        def full(*args,**kwargs):raise APIError(429,'fixture full')
        with patch.object(self.store,'queue',full):self.fail()
        event=self.incident()
        with self.store.db() as c:self.assertEqual(c.execute('SELECT id FROM deferred').fetchone()[0],event['id'])
        self.store.tick()
        with self.store.db() as c:self.assertEqual(c.execute("SELECT id FROM notices WHERE kind='failed'").fetchone()[0],event['id'])
    def test_subscription_idempotence_expiration_restart_and_unsubscribe(self):
        first=self.subscribe();second=self.subscribe();self.assertEqual(first,second);self.assertEqual(len(self.posts),1)
        restarted=Store(self.settings,self.store.sender,lambda:self.now);restarted.control.transport=self.transport
        self.assertEqual(restarted.control.subscribe(self.key,self.params)['id'],first['id'])
        self.fail();self.now+=3601;self.assertTrue(restarted.control.deliver_one())
        self.assertEqual(restarted.control.status(self.key)['runs'][0]['incidents'][0]['dot'][0]['state'],'cancelled')
        self.control.unsubscribe(self.key,self.params);self.control.unsubscribe(self.key,self.params)
    def test_callback_challenge_failure_does_not_activate(self):
        self.control.transport=lambda *x:(200,b'{"challenge":"wrong"}')
        result=rpc(self.control,self.key,{'jsonrpc':'2.0','id':1,'method':'events/subscribe','params':self.params})
        self.assertEqual(result['error']['code'],-32015)
        with self.store.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM subscriptions').fetchone()[0],0)
    def test_ssrf_signatures_redirects_and_payload_limits(self):
        body=b'{"fixture":1}';signed=headers(self.secret,'sub','event',self.now,body)
        self.assertTrue(verify_signature(self.secret,signed,body,self.now))
        self.assertFalse(verify_signature(self.secret,signed,body+b' ',self.now));self.assertFalse(verify_signature(self.secret,signed,body,self.now+301))
        signature=base64.b64encode(hmac.new(b'x'*32,b'event.'+str(int(self.now)).encode()+b'.'+body,hashlib.sha256).digest()).decode()
        self.assertEqual(signed['webhook-signature'],'v1,'+signature)
        for address in ['127.0.0.1','10.1.2.3','169.254.169.254','::1','224.0.0.1','ff02::1','100.64.0.1']:
            with patch.object(socket,'getaddrinfo',return_value=[(0,0,0,'',(address,443))]),self.assertRaises(APIError):public_post('https://fixture.invalid/events',body,signed)
        with self.assertRaises(APIError):public_post('http://fixture.invalid',body,signed)
        with self.assertRaises(APIError):public_post('https://fixture.invalid',b'x'*262145,signed)
    def test_restart_lease_retries_dead_letter_and_receipt_not_processing(self):
        self.subscribe();self.fail();self.response=503
        for n in range(8):
            self.assertTrue(self.control.deliver_one());self.now+=4000
            # refresh expiration for fixture so all retries test the transport rather than TTL
            with self.store.db() as c:c.execute('UPDATE subscriptions SET expires=?',(self.now+5000,))
            self.control=Store(self.settings,self.store.sender,lambda:self.now).control;self.control.transport=self.transport
        event=self.control.status(self.key)['runs'][0]['incidents'][0]
        self.assertEqual(event['dot'][0]['state'],'dead');self.assertEqual(event['dot'][0]['attempts'],8);self.assertEqual(event['processing'],'awaiting_review')
        ids=[x[0]['eventId'] for x in self.posts if 'eventId' in x[0]];self.assertEqual(len(set(ids)),1)
    def test_crash_inflight_lease_recovery(self):
        self.subscribe();self.fail()
        with self.store.db() as c:c.execute("UPDATE machine_outbox SET state='sending',attempts=1,lease=?",(self.now+30,))
        self.assertFalse(self.control.deliver_one());self.now+=31
        restarted=Store(self.settings,self.store.sender,lambda:self.now);restarted.control.transport=self.transport
        self.assertTrue(restarted.control.deliver_one());self.assertEqual(restarted.control.status(self.key)['runs'][0]['incidents'][0]['dot'][0]['state'],'accepted')
    def test_non_retryable_delivery_410_and_413(self):
        self.subscribe();self.fail();self.response=410;self.control.deliver_one()
        with self.store.db() as c:self.assertEqual(c.execute('SELECT state FROM machine_outbox').fetchone()[0],'dead');c.execute("UPDATE machine_outbox SET state='pending',next_at=0")
        self.response=413;self.control.deliver_one()
        with self.store.db() as c:self.assertEqual(c.execute('SELECT state FROM machine_outbox').fetchone()[0],'dead')
    def test_revoked_account_stops_delivery_and_tools_are_scoped(self):
        self.subscribe();self.fail();self.store.rotate(self.key);self.control.deliver_one()
        with self.store.db() as c:self.assertEqual(c.execute('SELECT state FROM machine_outbox').fetchone()[0],'cancelled')
        result=rpc(self.control,self.task['task_key'],{'jsonrpc':'2.0','id':1,'method':'tools/list'})
        self.assertIn('error',result)
    def test_logs_bounded_redacted_no_arbitrary_files_or_shell(self):
        self.control.append_log(self.key,self.task['id'],0,'password=abc token=xyz en_task_ABC user@example.com C:\\Users\\private\\key.txt https://private.invalid/key {"api_key":"quoted-value"} Bearer jwt-value')
        log=self.control.logs(self.key,self.task['id'])['text']
        for private in ['abc','xyz','ABC','user@example.com','key.txt','private.invalid','quoted-value','jwt-value']:self.assertNotIn(private,log)
        self.assertLessEqual(len(self.control.logs(self.key,self.task['id'],30)['text']),30)
        result=rpc(self.control,self.key,{'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'experiment_logs','arguments':{'run_id':self.task['id'],'path':'C:/secret'}}})
        self.assertIn('error',result)
    def test_simulation_guards_notification_budget_and_unknown_submission(self):
        self.subscribe();self.fail();aid=self.control.plan(self.key,self.incident()['id'],'checkpoint_resume')['id']
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'notification_unconfirmed')
        self.store.deliver_one();self.control.deliver_one()
        for change,reason in [({'version':'old'},'version_or_manifest'),({'lease_until':0},'lease_or_lock'),({'process_state':'running'},'process_not_confirmed_absent'),({'checkpoint_hash':'bad'},'checkpoint_incomplete')]:
            self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid,**change))['reason'],reason)
        with self.store.db() as c:c.execute('UPDATE registry SET budget=0')
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'budget_exhausted')
        with self.store.db() as c:c.execute('UPDATE registry SET budget=3')
        result=self.control.simulate(self.key,aid,self.proof(aid,outcome='unknown'));self.assertEqual(result['state'],'submission_unknown')
        self.assertTrue(self.control.simulate(self.key,aid,self.proof(aid))['duplicate'])
        with self.store.db() as c:c.execute('UPDATE registry SET version=version+1')
        self.assertEqual(self.control.plan(self.key,self.incident()['id'],'checkpoint_resume')['id'],aid)
        self.assertEqual(self.control.status(self.key)['runs'][0]['spent'],1)
    def test_mail_failure_blocks_recovery(self):
        aid=self.ready_action()
        with self.store.db() as c:c.execute("UPDATE notices SET state='dead' WHERE kind='failed'")
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'notification_unconfirmed')
    def test_pause_post_csrf_expected_version_and_stale_plan(self):
        aid=self.ready_action();csrf=self.control.csrf(self.key)
        with self.assertRaises(APIError):self.control.pause(self.key,self.task['id'],True,1,'bad')
        self.control.pause(self.key,self.task['id'],True,1,csrf)
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'paused')
        with self.assertRaises(APIError):self.control.pause(self.key,self.task['id'],True,1,csrf)
        self.control.pause(self.key,self.task['id'],False,2,csrf)
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'stale_plan')
        fresh=self.control.plan(self.key,self.incident()['id'],'checkpoint_resume')['id']
        self.assertNotEqual(fresh,aid)
        self.assertEqual(self.control.simulate(self.key,fresh,self.proof(fresh))['state'],'simulated')

    def test_foreign_and_unregistered_runs_not_accessible(self):
        foreign='en_account_foreign_fixture';enroll_owner(self.store,'foreign@example.invalid',digest(foreign))
        with self.assertRaises(APIError):self.control.status(foreign,self.task['id'])
        with self.assertRaises(APIError):self.control.logs(foreign,self.task['id'])
        unregistered=self.store.create_task(self.key,{'name':'Unregistered','notify_start':False})
        with self.assertRaises(APIError):self.control.logs(self.key,unregistered['id'])
        with self.assertRaises(APIError):self.control.subscribe(foreign,self.params)
        self.assertEqual(self.control.status(foreign)['runs'],[])

    def test_project_pause_and_checkpoint_manifest_validation(self):
        aid=self.ready_action()
        self.control.pause(self.key,self.task['id'],True,1,self.control.csrf(self.key),project=True)
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'paused')
        self.control.pause(self.key,self.task['id'],False,2,self.control.csrf(self.key),project=True)
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid))['reason'],'stale_plan')
        aid=self.control.plan(self.key,self.incident()['id'],'checkpoint_resume')['id']
        self.assertEqual(self.control.simulate(self.key,aid,self.proof(aid,outcome='failure'))['state'],'simulation_failed')
        self.assertTrue(self.control.simulate(self.key,aid,self.proof(aid))['duplicate'])
        other=self.store.create_task(self.key,{'name':'Invalid manifest','notify_start':False})
        with self.assertRaises(APIError):self.control.register(self.key,other['id'],'project',{'checkpoint_hash':'not-a-hash'})

    def test_mcp_discovery_and_strict_tools(self):
        for method in ['server/discover','events/list','tools/list']:
            result=rpc(self.control,self.key,{'jsonrpc':'2.0','id':1,'method':method})
            self.assertIn('result',result)
        result=rpc(self.control,self.key,{'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'experiment_status','arguments':{'run_id':self.task['id']}}})
        self.assertNotIn('csrf',result['result']['structuredContent'])
        result=rpc(self.control,self.key,{'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'shell','arguments':{'command':'echo'}}})
        self.assertIn('error',result)
        result=rpc(self.control,self.key,{'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':{},'arguments':{}}})
        self.assertIn('error',result)

    def test_standard_webhook_secret_rotation(self):
        first=self.subscribe();old=self.secret;self.secret='whsec_'+base64.b64encode(b'y'*32).decode();self.params['delivery']['secret']=self.secret
        self.assertEqual(self.subscribe()['id'],first['id']);self.fail();self.control.deliver_one()
        data,signed=self.posts[-1]
        self.assertTrue(verify_signature(old,signed,canonical(data).encode(),self.now))
        self.assertTrue(verify_signature(self.secret,signed,canonical(data).encode(),self.now))
    def test_retry_preserves_exact_utf8_body_and_id_with_fresh_signature(self):
        self.subscribe();self.fail();raw=[];original=self.transport
        def capture(url,body,signed):raw.append((body,signed.copy()));return original(url,body,signed)
        self.control.transport=capture;self.response=503;self.control.deliver_one();self.now+=31;self.response=202;self.control.deliver_one()
        self.assertEqual(len(raw),2);self.assertEqual(raw[0][0],raw[1][0]);self.assertEqual(raw[0][1]['webhook-id'],raw[1][1]['webhook-id'])
        self.assertNotEqual(raw[0][1]['webhook-timestamp'],raw[1][1]['webhook-timestamp']);self.assertNotEqual(raw[0][1]['webhook-signature'],raw[1][1]['webhook-signature'])
    def test_dns_rebinding_mixed_answers_and_tls_original_hostname(self):
        from endnote import events
        calls=[]
        class Connection:
            def __init__(self,host,address):calls.append((host,address))
            def request(self,*args,**kwargs):pass
            def getresponse(self):return type('R',(),{'status':200,'read':lambda _,n:b'{}'})()
            def close(self):pass
        public=[(0,0,0,'',('8.8.8.8',443))];private=[(0,0,0,'',('127.0.0.1',443))]
        with patch.object(socket,'getaddrinfo',side_effect=[public,private,public+private]),patch.object(events,'PinnedHTTPS',Connection):
            public_post('https://fixture.invalid/event',b'{}',{})
            with self.assertRaises(APIError):public_post('https://fixture.invalid/event',b'{}',{})
            with self.assertRaises(APIError):public_post('https://fixture.invalid/event',b'{}',{})
        self.assertEqual(calls,[('fixture.invalid','8.8.8.8')])

    def test_public_transport_pins_resolved_ip_tls_hostname_no_redirect(self):
        from endnote import events
        captured={}
        class Connection:
            def __init__(self,host,address):captured.update(host=host,address=address)
            def request(self,method,path,body,headers):captured.update(method=method,path=path,body=body)
            def getresponse(self):return type('Response',(),{'status':302,'read':lambda _,n:b'{}'})()
            def close(self):captured['closed']=True
        with patch.object(socket,'getaddrinfo',return_value=[(0,0,0,'',('8.8.8.8',443))]),patch.object(events,'PinnedHTTPS',Connection):
            status,_=public_post('https://fixture.invalid/path?q=one',b'{}',{})
        self.assertEqual(status,302);self.assertEqual(captured['host'],'fixture.invalid');self.assertEqual(captured['address'],'8.8.8.8');self.assertEqual(captured['path'],'/path?q=one');self.assertTrue(captured['closed'])
    def test_pause_submit_race_serializes_and_never_kills_run(self):
        aid=self.ready_action();barrier=threading.Barrier(2)
        def pause():barrier.wait();return self.control.pause(self.key,self.task['id'],True,1,self.control.csrf(self.key))
        def simulate():barrier.wait();return self.control.simulate(self.key,aid,self.proof(aid))
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda fn:fn(),[pause,simulate]))
        self.assertIn(results[1]['state'],{'blocked','simulated'})
        if results[1]['state']=='blocked':self.assertEqual(self.control.status(self.key)['runs'][0]['spent'],0)
        self.assertEqual(self.store.task_detail(self.key,self.task['id'])['status'],'failed')
    def test_human_changes_only_and_concurrent_idempotent_simulation(self):
        aid=self.ready_action();manual=self.control.plan(self.key,self.incident()['id'],'scientific_change')['id']
        self.assertEqual(self.control.simulate(self.key,manual,self.proof(manual))['reason'],'human_approval_required')
        with concurrent.futures.ThreadPoolExecutor(4) as pool:results=list(pool.map(lambda _:self.control.simulate(self.key,aid,self.proof(aid)),range(4)))
        self.assertEqual(sum(not x.get('duplicate',False) for x in results),1);self.assertEqual(self.control.status(self.key)['runs'][0]['spent'],1)

if __name__=='__main__':unittest.main()
