"""Build/test in a temporary tree, leaving existing dist and dirty files intact."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--evidence', required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = Path(args.evidence).resolve()
    output.mkdir(parents=True, exist_ok=True)
    sources = {}
    # Explicit code-only inventory; never copy state, dist, logs or populated env.
    folders = ('endnote', 'tests', 'scripts', 'deploy', 'skills/endnote/scripts')
    with tempfile.TemporaryDirectory(prefix='endnote-mcp-verify-') as folder:
        candidate = Path(folder)
        for name in folders:
            for path in (root / name).rglob('*'):
                if not path.is_file() or '__pycache__' in path.parts or path.suffix not in {'.py', '.js', '.cjs', '.css', '.html', '.svg'}:
                    continue
                relative = path.relative_to(root)
                dest = candidate / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
                sources[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        env = dict(os.environ, ENDNOTE_API_KEY='test-only-invalid', ENDNOTE_MAIL_ENABLED='false')
        options = {'cwd': candidate, 'env': env, 'capture_output': True, 'text': True,
                   'encoding': 'utf8', 'errors': 'replace', 'timeout': 120}
        if os.name == 'nt':
            options['creationflags'] = subprocess.CREATE_NO_WINDOW
        build = subprocess.run([sys.executable, 'scripts/package_release.py'], **options)
        (output / 'build.txt').write_text(build.stdout + build.stderr, encoding='utf8')
        if build.returncode:
            raise RuntimeError('isolated build failed; see build.txt')
        test = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'], **options)
        (output / 'python-tests.txt').write_text(test.stdout + test.stderr, encoding='utf8')
        result = {'local_only': True, 'production_modified': False, 'host_connected': False,
                  'actual_recovery_tested': False, 'dot_event_received': False,
                  'build_exit': build.returncode, 'test_exit': test.returncode,
                  'source_files': sources,
                  'candidate_archive_sha256': hashlib.sha256((candidate / 'dist/endnote-release.tar.gz').read_bytes()).hexdigest()}
        (output / 'local-result.json').write_text(json.dumps(result, indent=2), encoding='utf8')
        # This candidate includes existing dirty source; explicitly NOT deployment-ready.
        print(json.dumps({k: v for k, v in result.items() if k != 'source_files'}))
        raise SystemExit(test.returncode)


if __name__ == '__main__':
    main()
