"""Run the real worker with an isolated launchctl double on either platform."""
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from desk import jobs, macos

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')
FAKE = r"""
import os, plistlib, subprocess, sys
from pathlib import Path
root = Path(__file__).parent
if sys.argv[1] == 'bootstrap':
    if (root/'fail').exists():
        sys.exit(5)
    body = Path(sys.argv[3]).read_bytes()
    spec = plistlib.loads(body)
    (root/'submitted').write_bytes(body)
    if not (root/'skip').exists():
        subprocess.Popen(spec['ProgramArguments'], cwd=spec['WorkingDirectory'],
                         env=spec['EnvironmentVariables'], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=open(root/'err','a'))
elif sys.argv[1] == 'print':
    if (root/'lost').exists():
        sys.exit(113)
    print('    state = running')
else:
    sys.exit(1)
"""


class MacJobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='test desk ')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        control = self.root / 'launchctl'
        control.write_text('#!/usr/bin/env python3\n' + FAKE)
        control.chmod(0o700)
        self.env = dict(os.environ, DESK_HOME=str(self.root/'state'), DESK_SESSION_ID='mac-a',
                        DESK_LAUNCHCTL=str(control), DESK_LOG_ROOT=str(self.root/'logs'),
                        DESK_NOTIFY_SEND=shutil.which('true'), SAMPLE_SECRET='private')
        self.t = self.desk('add', 'test')
        self.desk('claim', self.t)

    def desk(self, *args, code=0):
        p = subprocess.run([BIN, *args], cwd=self.root, env=self.env, capture_output=True,
                           text=True, timeout=12)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        return (p.stderr if code else p.stdout).strip()

    def test_wait_and_environment(self):
        arg = '空 格; $(touch bad)'
        self.desk('run', self.t, '--', sys.executable, '-c',
                  "import os,sys,pathlib; pathlib.Path('result').write_text(sys.argv[1]);"
                  "assert os.getenv('DESK_SESSION_ID')=='mac-a'; assert not os.getenv('SAMPLE_SECRET')", arg)
        spec = plistlib.loads((self.root/'submitted').read_bytes())
        self.assertTrue(spec['LaunchOnlyOnce'] and spec['RunAtLoad'])
        self.assertFalse(spec['KeepAlive'])
        self.assertEqual((self.root/'result').read_text(), arg)
        self.assertFalse((self.root/'bad').exists())
        self.assertIn('成功', self.desk('jobs', self.t))
        self.desk('run', self.t, '--', sys.executable, '-c', 'exit(9)', code=9)

    def test_async(self):
        out = self.desk('run', self.t, '--no-wait', '--', 'true')
        self.assertIn('local.agent-desk.job.', out)
        for _ in range(30):
            if '成功' in self.desk('jobs', self.t):
                break
            time.sleep(.1)
        else:
            self.fail('worker did not finish')

    def test_failure_and_limits(self):
        self.assertIn('--mem', self.desk('run', self.t, '--mem', '1G', '--', 'true', code=2))
        self.assertFalse((self.root/'submitted').exists())
        (self.root/'fail').touch()
        self.assertIn('launchd', self.desk('run', self.t, '--', 'true', code=2))
        self.assertIn('失败', self.desk('jobs', self.t))
        self.desk('handoff', self.t, '--note', 'retry')

    def test_lost(self):
        (self.root/'skip').touch()
        (self.root/'lost').touch()
        self.desk('run', self.t, '--', 'true', code=2)
        self.assertIn('丢失', self.desk('jobs', self.t))

    def test_launchctl_status(self):
        for output, code, expected in [('state = exited', 0, 'inactive'),
                                       ('', 1, 'unknown'), ('state = running', 0, 'active')]:
            with patch.object(macos, 'control', return_value=subprocess.CompletedProcess(
                    [], code, output, '')):
                self.assertEqual(macos.state('sample'), expected)

    def test_notification_uses_arguments(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'platform', 'darwin'), \
                patch.object(subprocess, 'run') as run:
            run.return_value.returncode = 0
            jobs.notify(None, None, None, '"quoted"\nline', title='--title')
            command = run.call_args.args[0]
            self.assertEqual(command[0], '/usr/bin/osascript')
            self.assertEqual(command[-2:], ['--title', '"quoted"\nline'])
            self.assertNotIn('quoted', command[2])
