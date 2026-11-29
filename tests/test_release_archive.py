"""Test only the pure archive validator, never activation or host operations."""
import ast
import hashlib
import io
import json
import tarfile
import unittest
from pathlib import Path, PurePosixPath


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path=Path(__file__).resolve().parents[1]/'deploy/activate.py'
        tree=ast.parse(path.read_text(encoding='utf8'))
        function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='validate_archive')
        namespace={'hashlib':hashlib,'io':io,'json':json,'tarfile':tarfile,'PurePosixPath':PurePosixPath}
        exec(compile(ast.Module(body=[function],type_ignores=[]),str(path),'exec'),namespace)
        cls.validate=staticmethod(namespace['validate_archive'])
    def make(self,files):
        data=dict(files);data['MANIFEST.json']=json.dumps({'format':1,'files':{k:hashlib.sha256(v).hexdigest() for k,v in data.items()}}).encode()
        buffer=io.BytesIO()
        with tarfile.open(fileobj=buffer,mode='w:gz') as archive:
            for name,value in data.items():
                info=tarfile.TarInfo(name);info.size=len(value);archive.addfile(info,io.BytesIO(value))
        return buffer.getvalue()
    def test_exact_vendor_metadata_and_license_supported(self):
        files={'endnote/server.py':b'pass','endnote/_vendor/oauthlib-3.3.1.dist-info/METADATA':b'fixture metadata','endnote/_vendor/oauthlib-3.3.1.dist-info/licenses/LICENSE':b'fixture license'}
        self.assertEqual(self.validate(self.make(files)),files)
    def test_member_bounds_paths_and_arbitrary_extensions_still_rejected(self):
        for files in [{'../escape.py':b'x'},{'/absolute.py':b'x'},{'endnote/secret.txt':b'x'},{'endnote/_vendor/foreign/LICENSE':b'x'},{'endnote/server.py':b'x'*2_000_001},{'endnote/'+str(n)+'.py':b'pass' for n in range(128)}]:
            with self.assertRaises(RuntimeError):self.validate(self.make(files))
    def test_real_local_release_manifest(self):
        path=Path(__file__).resolve().parents[1]/'dist/endnote-release.tar.gz'
        if not path.exists():self.skipTest('run local package builder for release check')
        files=self.validate(path.read_bytes());self.assertIn('endnote/oauth_builtin.py',files);self.assertIn('endnote/_vendor/oauthlib-3.3.1.dist-info/licenses/LICENSE',files)


if __name__=='__main__':unittest.main()
