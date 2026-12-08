import tempfile,unittest,json
from pathlib import Path
from endnote.guard_sources import inspect_experiment,inspect_archive
class SourceTests(unittest.TestCase):
 def test_numeric_receipt_is_not_scientific_acceptance(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);(p/'execution.json').write_text(json.dumps(dict(state='exited',exit_code=0)));(p/'summary.json').write_text(json.dumps(dict(numerical_completed=True)))
   r=inspect_experiment(p,[dict(execution='execution.json',numerical='summary.json',predicate={'numerical_completed':True})]);self.assertEqual(r['completed'],1);self.assertEqual(r['accepted'],0);self.assertEqual(r['execution'],'finished')
 def test_missing_source_never_counts(self):
  with tempfile.TemporaryDirectory() as tmp:
   r=inspect_experiment(tmp,[dict(execution='missing',numerical='missing',predicate={'numerical_completed':True})]);self.assertEqual(r['completed'],0);self.assertEqual(r['execution'],'unknown')
 def test_source_path_escape_rejected(self):
  with tempfile.TemporaryDirectory() as tmp:
   with self.assertRaises(ValueError):inspect_experiment(tmp,[dict(execution='../outside',numerical='missing',predicate={'x':True})])
 def archive(self,**changed):
  manifest={'files':[dict(file_id='one',size=3,md5='abc')],'catalog_file_id':'catalog','catalog_md5':'sealed'}
  cloud={'one':dict(id='one',size='3',md5Checksum='abc'),'catalog':dict(id='catalog',md5Checksum='sealed')};cloud.update(changed)
  return inspect_archive(manifest,cloud.get)
 def test_archive_metadata_verified_but_cleanup_not_granted(self):
  r=self.archive();self.assertEqual(r['acceptance'],'passed');self.assertFalse(r['cleanup_verified'])
 def test_uploaded_but_catalog_pending_is_not_complete(self):
  r=self.archive(catalog=None);self.assertEqual(r['completed'],1);self.assertEqual(r['acceptance'],'pending')
 def test_hash_mismatch_cannot_finish_archive(self):
  r=self.archive(one=dict(id='one',size=3,md5Checksum='wrong'));self.assertEqual(r['completed'],0)
 def test_cloud_trash_is_not_archive(self):
  r=self.archive(one=dict(id='one',size=3,md5Checksum='abc',trashed=True));self.assertEqual(r['acceptance'],'pending')
