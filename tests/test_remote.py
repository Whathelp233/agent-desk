"""Transport and durable replay tests. No network or real user manager needed."""

import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')


class Remote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'remote project'
        self.root.mkdir()
        (self.root / 'AGENTS.md').write_text('server only')
        self.config = self.base / '.config/agent-desk/remote.json'
        self.config.parent.mkdir(parents=True)
        self.data = dict(
            version=1,
            device='build',
            roots={'sample': dict(path=str(self.root), marker='AGENTS.md')},
            targets={'worker': dict(host='example.test', device='build', project='sample')},
        )
        self.save()
        self.env = dict(
            os.environ,
            HOME=str(self.base),
            DESK_HOME=str(self.base / 'state'),
            DESK_SESSION_ID='first',
            DESK_LOG_ROOT=str(self.base / 'log'),
            DESK_SYSTEMD_RUN=str(self.base / 'fake-systemd'),
            DESK_SYSTEMCTL=str(self.base / 'fake-status'),
            DESK_NOTIFY_SEND=shutil.which('true'),
            BIN=BIN,
            PATH=str(self.base) + os.pathsep + os.environ['PATH'],
        )
        for key in ('DESK_LAUNCHCTL', 'DESK_JOB_ID'):
            self.env.pop(key, None)
        self.script(
            'ssh',
            '''import os,sys,subprocess,pathlib,json
assert sys.argv[-1]=='exec "$HOME/.local/bin/desk" remote-receive'
assert '-oBatchMode=yes' in sys.argv and '-oStrictHostKeyChecking=yes' in sys.argv
assert sys.argv[-2]=='example.test'
if os.environ.get('OFFLINE'): sys.exit(255)
p=subprocess.run([os.environ['BIN'],'remote-receive'],stdout=subprocess.PIPE)
if os.environ.get('LOSE_REPLY'): sys.exit(255)
sys.stdout.buffer.write(p.stdout)
sys.exit(p.returncode)''',
        )
        self.script(
            'fake-systemd',
            '''import subprocess,sys,pathlib,os
with (pathlib.Path.home()/'starts').open('a') as f: print('start',file=f)
wd=next(x.split('=',1)[1] for x in sys.argv if x.startswith('--working-directory='))
subprocess.run(sys.argv[sys.argv.index('--')+1:],cwd=wd)''',
        )
        self.script('fake-status', "print('LoadState=loaded\\nActiveState=active')")
        self.local('list')

    def save(self):
        self.config.write_text(json.dumps(self.data))
        self.config.chmod(0o600)

    def script(self, name, body):
        path = self.base / name
        path.write_text('#!/usr/bin/env python3\n' + body + '\n')
        path.chmod(0o700)

    def local(self, *args, fail=False):
        p = subprocess.run(
            [BIN, *args], env=self.env, cwd=self.base, text=True, capture_output=True, timeout=15
        )
        self.assertEqual(bool(p.returncode), fail, (p.stdout, p.stderr))
        return p.stderr if fail else p.stdout

    def call(self, *args, fail=False):
        raw = self.local('remote', 'worker', *args, fail=fail)
        return raw if fail else json.loads(raw)['result']

    def test_receipt_survives_disconnect(self):
        args = ('run', 'build-1', '--', 'echo', 'literal ; $(touch injected)')
        self.env['LOSE_REPLY'] = '1'
        self.call(*args, fail=True)
        del self.env['LOSE_REPLY']
        self.assertEqual(self.call('status', 'build-1')['exit_code'], 0)
        self.assertTrue(self.call(*args)['reused'])
        self.assertEqual(self.call('tail', 'build-1')['log'].strip(), args[-1])
        self.assertFalse((self.root / 'injected').exists())
        self.call('run', 'build-1', '--', 'true', fail=True)
        self.assertEqual((self.base / 'starts').read_text(), 'start\n')

    def test_concurrent(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.call('run', 'unique', '--', 'true'), range(2)))
        self.assertEqual(sorted(r['reused'] for r in replies), [False, True])
        self.assertEqual(replies[0]['ticket'], replies[1]['ticket'])
        self.assertEqual((self.base / 'starts').read_text(), 'start\n')

    def test_ownership(self):
        self.call('run', 'x', '--', 'pwd')
        self.assertEqual(self.call('tail', 'x')['log'].strip(), str(self.root))
        self.env['DESK_SESSION_ID'] = 'other'
        self.call('claim', 'x', fail=True)
        self.call('done', 'x', 'reviewed', fail=True)
        self.env['DESK_SESSION_ID'] = 'first'
        self.call('handoff', 'x', 'review next')
        self.env['DESK_SESSION_ID'] = 'other'
        self.assertEqual(self.call('claim', 'x')['handoff'], 'review next')
        self.assertEqual(self.call('done', 'x', 'reviewed')['end'], 'done')

    def test_bad_target(self):
        self.assertIn('worker', self.local('remote', 'list'))
        self.data['targets']['worker']['host'] = '-oProxyCommand=anything'
        self.save()
        self.call('info', fail=True)
        self.data['targets']['worker'].update(host='example.test', device='different')
        self.save()
        self.call('run', 'a', '--', 'true', fail=True)
        self.data['targets']['worker']['device'] = 'build'
        self.save()
        (self.root / 'AGENTS.md').unlink()
        self.call('run', 'a', '--', 'true', fail=True)
        self.root.rmdir()
        self.call('run', 'a', '--', 'true', fail=True)
        self.assertFalse((self.base / 'starts').exists())

    def test_receipt_list_and_revision_guard(self):
        self.assertEqual(self.call('tasks'), [])
        self.call('run', 'readonly', '--revision', 'invalid', '--', 'true', fail=True)
        self.assertEqual(self.call('tasks'), [])
        self.assertEqual(self.call('rules')['files'], ['AGENTS.md'])
        self.call('run', 'check', '--', 'true')
        self.assertEqual(self.call('tasks')[0]['key'], 'check')
        self.assertEqual(self.call('lessons', 'irrelevant'), [])

    def test_failed_job_and_invalid_options(self):
        self.call('run', 'bad', '--', 'false')
        self.assertEqual(self.call('status', 'bad')['exit_code'], 1)
        self.call('done', 'bad', 'ok', fail=True)
        self.call('run', 'bad2', '--lock', 'sim', '--lock', 'sim', '--', 'true', fail=True)
        self.call('run', 'bad3', '--', 'desk', 'hold', 'lift', 'sample', fail=True)
        self.assertEqual((self.base / 'starts').read_text(), 'start\n')

    def test_offline_and_permissions(self):
        self.config.chmod(0o644)
        self.local('remote', 'list', fail=True)
        self.save()
        self.env['OFFLINE'] = '1'
        self.call('run', 'one', '--', 'touch', 'oops', fail=True)
        self.assertFalse((self.base / 'oops').exists())
        self.assertFalse((self.base / 'starts').exists())

    def test_hold_blocks_host(self):
        self.local(
            'hold',
            'add',
            'device',
            '--name',
            'test',
            '--host',
            'example.test',
            '--reason',
            'offline',
        )
        self.assertIn('device', self.call('run', 'blocked', '--', 'true', fail=True))
        self.assertFalse((self.base / 'starts').exists())
