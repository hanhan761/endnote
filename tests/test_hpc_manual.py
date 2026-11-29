import ast,json,subprocess,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from endnote.service import Store,Settings,APIError,digest
from scripts.enroll_owner import enroll_owner
from endnote.web.hpc_agent import cycle,failed,collect_once
class ManualHPC(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.now=1700000000.
  self.store=Store(Settings(str(Path(self.tmp.name)/'state.db')),clock=lambda:self.now)
  for owner in ['one@example.com','two@example.com']:enroll_owner(self.store,owner,digest(owner))
  with self.store.db() as c:
   self.token=c.execute('SELECT token FROM dashboards WHERE recipient_hash=?',(digest('one@example.com'),)).fetchone()[0]
   self.other=c.execute('SELECT token FROM dashboards WHERE recipient_hash=?',(digest('two@example.com'),)).fetchone()[0]
  self.machine=self.store.machines.create(self.token,dict(name='Tianhe',kind='hpc'));self.hpc=self.store.machines.hpc
 def good(self):return dict(connected=True,error_code='none',collected_at=self.now,partition=dict(idle=1,allocated=1135,mixed=0,unavailable=912),account=dict(running_nodes=60,running_cpus=960,pending_jobs=1,node_limit=100),jobs=[dict(id='12345',name='demo-job',state='PENDING',nodes=60,cpus=960,elapsed='0:00',reason='Priority')],truncated=False)
 def click(self):return self.hpc.request(self.token,self.machine['id'],{})
 def claim(self):return self.hpc.poll(self.machine['machine_key'],self.machine['id'],{})
 def finish(self,ident,payload):return self.hpc.finish(self.machine['machine_key'],self.machine['id'],dict(request_id=ident,snapshot=payload))
 def test_only_click_creates_query_and_claim_once(self):
  for _ in range(3):self.assertIsNone(self.claim()['request']);self.store.machines.list(self.token)
  request=self.click();self.assertEqual(self.click()['id'],request['id'])
  self.assertEqual(self.claim()['request']['id'],request['id']);self.assertIsNone(self.claim()['request'])
  self.finish(request['id'],self.good());self.now+=3600
  item=self.store.machines.list(self.token)[0];self.assertEqual(item['state'],'snapshot');self.assertFalse(item['bridge_online']);self.assertEqual(item['metrics']['hpc']['partition']['idle'],1)
  self.assertIsNone(self.claim()['request'])
 def test_failure_retains_success_and_expired_result_cannot_override(self):
  first=self.click();self.claim();self.finish(first['id'],self.good());self.now+=61
  second=self.click();self.claim();self.finish(second['id'],failed('connection_timeout'))
  item=self.store.machines.list(self.token)[0];self.assertEqual(item['query']['state'],'failed');self.assertTrue(item['metrics']['hpc']['connected'])
  self.now+=61;third=self.click();self.claim();self.now+=181
  with self.assertRaises(APIError):self.finish(third['id'],self.good())
  fourth=self.click();self.assertNotEqual(third['id'],fourth['id'])
 def test_scope_commands_disable_and_telemetry_isolation(self):
  with self.assertRaises(APIError):self.hpc.request(self.other,self.machine['id'],{})
  with self.assertRaises(APIError):self.hpc.poll('wrong',self.machine['id'],{})
  for data in [dict(command='ssh host'),dict(url='http://internal'),dict(profile='/tmp/x')]:
   with self.assertRaises(APIError):self.hpc.request(self.token,self.machine['id'],data)
  with self.assertRaises(APIError):self.store.machines.ingest(self.machine['machine_key'],self.machine['id'],{})
  self.store.machines.enable(self.token,self.machine['id'],False)
  with self.assertRaises(APIError):self.claim()
  with self.assertRaises(APIError):self.click()
  self.assertNotIn(self.machine['machine_key'],json.dumps(self.store.machines.list(self.token)))
 def test_strict_result_shape_and_no_invented_failure_metrics(self):
  for payload in [dict(self.good(),command='bad'),dict(self.good(),collected_at=float('nan')),dict(self.good(),connected=False),dict(failed('query_failed'),jobs=self.good()['jobs'])]:
   with self.assertRaises(APIError):self.hpc.validate(payload)
 def test_http_click_poll_result_end_to_end(self):
  from endnote.server import Server
  from urllib.request import Request,urlopen
  server=Server(('127.0.0.1',0),self.store);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
  def close():server.shutdown();thread.join(3);server.server_close()
  self.addCleanup(close);base='http://127.0.0.1:'+str(server.server_address[1])+'/endnote'
  def post(path,data,key=None):
   headers={'Content-Type':'application/json'}
   if key:headers['Authorization']='Bearer '+key
   with urlopen(Request(base+path,json.dumps(data).encode(),headers),timeout=5) as r:return r.status,json.load(r)
  _,created=post('/v1/dashboard/'+self.token+'/machines',dict(name='Download',kind='hpc'));compile(created['script'],'downloaded.py','exec');self.assertIn('tianhe_snapshot',created['script'])
  status,q=post('/v1/dashboard/'+self.token+'/machines/'+self.machine['id']+'/query',{});self.assertEqual(status,202)
  route='/v1/machines/'+self.machine['id']+'/query/'
  self.assertEqual(post(route+'poll',{},self.machine['machine_key'])[1]['request']['id'],q['id'])
  self.assertEqual(post(route+'result',dict(request_id=q['id'],snapshot=self.good()),self.machine['machine_key'])[1]['state'],'done')
 def test_idle_bridge_never_collects_and_each_claim_collects_once(self):
  collector=Mock(return_value=self.good());api=Mock(return_value={'request':None});self.assertFalse(cycle({},collector,api));collector.assert_not_called()
  api=Mock(side_effect=[dict(request=dict(id='a'*32,operation='tianhe_snapshot')),dict(ok=True)])
  self.assertTrue(cycle({},collector,api));self.assertEqual(collector.call_count,1)
  api=Mock(return_value=dict(request=dict(id='b'*32,operation='arbitrary_command')))
  with self.assertRaises(ValueError):cycle({},collector,api)
  self.assertEqual(collector.call_count,1)
 def test_bridge_uses_verified_public_client_identifier(self):
  from endnote.web.hpc_agent import request
  response=Mock();response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False);response.read.return_value=b'{"request":null}'
  opener=Mock();opener.open.return_value=response
  with patch('endnote.web.hpc_agent.build_opener',return_value=opener):
   request(dict(url='https://fixture.invalid',id='a'*32,machine_key='fixture-key'),'poll',{})
  self.assertTrue(opener.open.call_args.args[0].get_header('User-agent').startswith('endnote/'))
 def test_generated_helper_compiles_and_has_one_jsonline(self):
  def child(args,**kwargs):
   compile(args[-1],'<helper>','exec');self.assertEqual(json.loads(kwargs['input']),{'action':'close'})
   return subprocess.CompletedProcess(args,0,json.dumps({'snapshot':self.good()}),'')
  with patch('endnote.web.hpc_agent.Path.is_file',return_value=True),patch('endnote.web.hpc_agent.subprocess.run',side_effect=child),patch('endnote.web.hpc_agent.recover_observers'):self.assertTrue(collect_once()['connected'])
 def test_manual_success_exposes_verified_preflight_exit_code(self):
  import types
  published=[];client=Mock();out=Mock();err=Mock()
  out.read.return_value=json.dumps(self.good()).encode();out.channel.recv_exit_status.return_value=0;err.read.return_value=b''
  client.exec_command.return_value=(None,out,err)
  helper=types.ModuleType('yun_tianhe_password')
  def main(args):
   result=helper.run_read_only(client,'preflight')
   if result.get('exit_code')==0:published.append(True)
   self.assertTrue(result['snapshot']['connected']);return 0
  helper.main=main
  def child(args,**kwargs):
   with patch.dict('sys.modules',{'yun_tianhe_password':helper}):
    with self.assertRaises(SystemExit) as ended:exec(compile(args[-1],'<manual-helper>','exec'),{})
   self.assertEqual(ended.exception.code,0)
   return subprocess.CompletedProcess(args,0,json.dumps({'snapshot':self.good()}),'')
  with patch('endnote.web.hpc_agent.Path.is_file',return_value=True),patch('endnote.web.hpc_agent.subprocess.run',side_effect=child),patch('endnote.web.hpc_agent.recover_observers'):self.assertTrue(collect_once()['connected'])
  self.assertEqual(published,[True])
 def test_successful_manual_query_requests_registered_observer_recovery(self):
  result=subprocess.CompletedProcess([],0,json.dumps({'snapshot':self.good()}),'')
  with patch('endnote.web.hpc_agent.Path.is_file',return_value=True),patch('endnote.web.hpc_agent.subprocess.run',return_value=result),patch('endnote.web.hpc_agent.recover_observers') as recovery:
   self.assertTrue(collect_once()['connected']);recovery.assert_called_once_with()
 def test_failed_query_never_requests_observer_recovery(self):
  result=subprocess.CompletedProcess([],2,json.dumps(dict(state='stopped',phase='password_authentication')),'')
  with patch('endnote.web.hpc_agent.Path.is_file',return_value=True),patch('endnote.web.hpc_agent.subprocess.run',return_value=result),patch('endnote.web.hpc_agent.recover_observers') as recovery:
   self.assertFalse(collect_once()['connected']);recovery.assert_not_called()
if __name__=='__main__':unittest.main()
