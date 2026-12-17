import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='desk install ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.bin = self.home/'.local/bin'
        self.target = self.bin/'desk'
        self.env = dict(os.environ, HOME=str(self.home), DESK_HOME=str(self.home/'data'))
        self.env.pop('DESK_ACCEPT_BIN', None)

    def install(self, *args, code=0):
        p = subprocess.run([sys.executable, ROOT/'tools/install.py', *args],
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stderr)

    def test_isolated_launcher_and_bundled_check(self):
        self.install()
        self.assertFalse(self.target.exists())
        self.install('--apply')
        self.install('--apply')
        for tool in ('git', 'true'):
            (self.bin/tool).symlink_to(shutil.which(tool))
        self.env['PATH'] = str(self.bin)
        def run(*args):
            return subprocess.check_output([self.target,*args], env=self.env,
                                           cwd=self.home, text=True).strip()
        ticket = run('add','本地验收')
        run('claim',ticket)
        run('accept',ticket,'--name','smoke','--test','true')
        self.assertIn('pass', run('checks',ticket))
        run('done',ticket)

    def test_existing_launcher_preserved(self):
        self.bin.mkdir(parents=True)
        self.target.write_text('original')
        self.install('--apply', code=2)
        self.assertEqual(self.target.read_text(), 'original')
        self.target.unlink()
        self.target.symlink_to(ROOT/'bin/desk')
        self.install('--apply', code=2)
        self.assertTrue(self.target.is_symlink())
