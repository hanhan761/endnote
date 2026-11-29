import importlib.util,json,os,subprocess,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from urllib.error import URLError
from endnote.web import hpc_agent as b
class BridgeTransport(unittest.TestCase):
 def test_api_ignores_broken_system_http_proxy(self):
  response=Mock();response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False);response.read.return_value=b'{"request":null}'
  opener=Mock();opener.open.return_value=response
  with patch.object(b,'urlopen',side_effect=URLError('proxy reset')),patch.object(b,'build_opener',return_value=opener,create=True) as build:
   self.assertEqual(b.request(dict(url='https://am.matterswarm.com/endnote',id='a'*32,machine_key='fixture-key'),'poll',{}),{'request':None})
  self.assertTrue(build.called);self.assertEqual(build.call_args.args[0].proxies,{})
 @unittest.skipUnless(os.name=='nt','real Windows byte lock')
 def test_second_bridge_exits_cleanly_when_first_holds_lock(self):
  import msvcrt
  with tempfile.TemporaryDirectory() as tmp:
   directory=Path(tmp)/'yun/hpc-machine';directory.mkdir(parents=True);lock=directory/('a'*32+'.lock');lock.write_bytes(b'0')
   config=Path(tmp)/'fixture.json';config.write_text(json.dumps(dict(url='https://am.matterswarm.com/endnote',id='a'*32,machine_key='fixture-key')))
   with lock.open('r+b') as held:
    msvcrt.locking(held.fileno(),msvcrt.LK_NBLCK,1)
    try:
     result=subprocess.run([sys.executable,'-X','utf8',str(Path(b.__file__)),'--config',str(config),'--once'],env=dict(os.environ,LOCALAPPDATA=tmp),capture_output=True,text=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
    finally:held.seek(0);msvcrt.locking(held.fileno(),msvcrt.LK_UNLCK,1)
   self.assertEqual(result.returncode,3,result.stderr);self.assertNotIn('Traceback',result.stderr)
if __name__=='__main__':unittest.main(verbosity=2)
