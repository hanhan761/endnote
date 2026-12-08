import json,hashlib,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from scripts import progress_guard_observer as observer
class ObserverTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  (self.root/'frozen').write_text('locked');(self.root/'key').write_text('fixture-only')
  self.config=dict(endpoint='http://127.0.0.1:1/verification',state_file=str(self.root/'state.json'),credential_file=str(self.root/'key'),contract_sha256='a'*64,attempt='1',source_id='source',root=str(self.root),cases=[],version_files={n:str(self.root/'frozen') for n in ('code','config','rules')},version_sha256={n:hashlib.sha256(b'locked').hexdigest() for n in ('code','config','rules')})
  self.profile=self.root/'profile.json';self.profile.write_text(json.dumps(self.config))
 def evidence(self):return dict(execution='running',completed=1,accepted=0,acceptance='pending',cleanup_verified=False,evidence_sha256='b'*64)
 def test_lost_response_retries_same_frame_and_sample_time(self):
  sent=[]
  class Response:
   status=200
   def __enter__(self):return self
   def __exit__(self,*args):pass
  class Opener:
   def open(self,request,timeout):
    sent.append(json.loads(request.data))
    if len(sent)==1:raise TimeoutError('lost response')
    return Response()
  with patch.object(observer,'inspect_experiment',return_value=self.evidence()),patch.object(observer,'build_opener',return_value=Opener()):
   with self.assertRaises(TimeoutError):observer.once(self.profile)
   observer.once(self.profile)
  self.assertEqual(sent[0],sent[1]);self.assertEqual(json.loads((self.root/'state.json').read_text())['sequence'],1)
 def test_hot_modified_code_is_blocked_before_network(self):
  (self.root/'frozen').write_text('changed')
  with patch.object(observer,'build_opener') as network:
   with self.assertRaises(ValueError):observer.once(self.profile)
   network.assert_not_called()
 def test_terminal_cursor_does_not_reread_deleted_staging(self):
  (self.root/'state.json').write_text(json.dumps(dict(execution='finished',sequence=2)))
  (self.root/'frozen').unlink()
  with patch.object(observer,'inspect_experiment') as source:self.assertEqual(observer.once(self.profile),'finished');source.assert_not_called()
