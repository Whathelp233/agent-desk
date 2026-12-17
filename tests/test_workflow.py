import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from desk.mcp import command_args

BIN = str(Path(__file__).resolve().parents[1] / 'bin' / 'desk')

# An independent runner double keeps the Desk suite usable without codex-accept.
RUNNER = """import argparse, json, os, pathlib, shlex, time
p = argparse.ArgumentParser()
for name in ['report-dir','ticket','timeout']:
    p.add_argument('--'+name)
for name in ['test','build','pending']:
    p.add_argument('--'+name, action='append',default=[])
a = p.parse_args()
folder = pathlib.Path(a.report_dir)
folder.mkdir()
if 'wait' in a.test:
    pathlib.Path('running').touch()
    for i in range(300):
        if pathlib.Path('release').exists(): break
        time.sleep(.02)
if 'missing' in a.test: exit(0)
status = 'fail' if 'fail' in a.test else 'partial' if a.pending or not a.test else 'pass'
checks = [dict(stage=k, argv=shlex.split(cmd), status=status, exit_code=0)
          for k in ['build','test'] for cmd in getattr(a,k)]
data = dict(schema_version=1, ticket=a.ticket, cwd=os.getcwd(), status=status,
            checks=checks, pending=a.pending, ended_at='2026-12-17T12:00:00+08:00')
if 'wrong' in a.test: data['ticket']='T-9999'
if 'empty' in a.test: data['checks']=[]
(folder / 'report.json').write_text(json.dumps(data))
exit(dict(pass_=0,partial=3,fail=1).get(status,0))
"""


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        runner = self.root / 'runner'
        runner.write_text('#!' + sys.executable + '\n' + RUNNER)
        runner.chmod(0o700)
        self.env = dict(os.environ, DESK_HOME=str(self.root/'state'), DESK_LOCK_POLL_S='0.02',
                        DESK_ACCEPT_BIN=str(runner), DESK_SYSTEMD_RUN='/nonexistent',
                        DESK_LOG_ROOT=str(self.root/'logs'), DESK_NOTIFY_SEND=shutil.which('true'))
        self.env.pop('DESK_JOB_ID', None)
        self.parent = self.desk('add', '主单')

    def desk(self, *args, code=0):
        r = subprocess.run([BIN, *args], env=self.env, cwd=self.root, text=True,
                           capture_output=True, timeout=10)
        self.assertEqual(r.returncode, code, (r.stdout, r.stderr))
        return (r.stderr if code else r.stdout).strip()

    def test_diamond(self):
        a = self.desk('add', '甲', '--parent', self.parent)
        b = self.desk('add', '乙', '--parent', self.parent)
        c = self.desk('add', '丙', '--parent', self.parent, '--needs', a, '--needs', b)
        rows = json.loads(self.desk('plan', self.parent, '--json'))
        self.assertEqual([r['id'] for r in rows if r['available']], [a,b])
        self.assertEqual(rows[-1]['waiting_for'], [a,b])
        self.assertIn('阶段：waiting', self.desk('show', c))
        self.desk('done', a)
        for cmd in [('claim', c), ('run', c, '--', 'true'), ('report', c, 'ready'),
                    ('accept', c, '--test', 'ok'), ('done', c), ('done', self.parent)]:
            self.assertIn(b, self.desk(*cmd, code=3))
        self.desk('done', b)
        self.desk('claim', c)
        self.desk('done', c)
        self.desk('done', self.parent)

    def test_dropped_prerequisite_does_not_unlock(self):
        task = self.desk('add', '依赖', '--needs', self.parent)
        self.desk('drop', self.parent, '--reason', '取消')
        self.desk('claim', task, code=3)

    def test_cycle_rolls_back(self):
        branch = self.desk('add', '分支', '--parent', self.parent)
        via = self.desk('add', '间接', '--needs', self.parent)
        self.desk('add', '冲突', '--parent', branch, '--needs', via, code=2)
        self.desk('add', '自依赖', '--parent', self.parent, '--after', self.parent, code=2)
        self.desk('add', '无效', '--needs', 'T-9999', code=4)
        self.assertEqual(len(self.desk('list').splitlines()), 3)

    def test_named_gates_and_retry(self):
        t = self.desk('add', '验收', '--check', 'offline', '--check', 'unit')
        self.desk('accept', t, '--name', 'unit', '--build', 'prepare', '--test', 'ok')
        self.assertIn('offline=missing', self.desk('done', t, code=3))
        self.desk('accept', t, '--name', 'offline', '--test', 'fail', code=1)
        self.desk('accept', t, '--name', 'offline', '--test', 'ok', '--pending', '真机', code=3)
        self.desk('report', t, 'ready', code=3)
        self.desk('accept', t, '--name', 'offline', '--test', 'ok')
        self.desk('report', t, 'ready')
        self.desk('accept', t, '--name', 'unit', '--test', 'fail', code=1)
        self.assertNotIn('阶段：review', self.desk('show', t))
        self.desk('done', t, code=3)
        self.desk('accept', t, '--name', 'unit', '--test', 'ok')
        self.desk('done', t)
        stats = json.loads(self.desk('checks', t, '--json'))
        self.assertEqual(stats['summary']['first_pass_rate'], .5)
        self.assertEqual(stats['summary']['attempts'], 6)
        self.assertEqual(len({r['report'] for r in stats['runs']}), 6)
        self.desk('accept', t, '--test', 'ok', code=3)

    def test_new_child_invalidates_parent_check(self):
        t = self.parent
        self.desk('accept', t, '--test', 'ok')
        c = self.desk('add', '追加需求', '--parent', t)
        self.desk('accept', t, '--test', 'ok', code=3)
        self.desk('done', c)
        self.assertIn('missing', self.desk('done', t, code=3))
        self.desk('accept', t, '--test', 'ok')
        self.desk('done', t)

    def test_later_work_invalidates_checks_and_active_job_blocks_review(self):
        t = self.parent
        self.desk('accept', t, '--test', 'ok')
        self.desk('report', t, 'ready')
        self.env['DESK_SYSTEMD_RUN'] = shutil.which('true')
        self.desk('run', t, '--no-wait', '--', 'build')
        for cmd in [('report', t, 'ready'), ('done', t), ('accept', t, '--test', 'ok')]:
            self.assertIn('后台工作', self.desk(*cmd, code=3))
        self.desk('job-exec', '1', '--', shutil.which('true'))
        self.assertIn('missing', self.desk('done', t, code=3))
        self.desk('accept', t, '--test', 'ok')
        self.desk('done', t)

    def test_background_acceptance_preserves_other_checks(self):
        t = self.parent
        self.desk('claim', t)
        self.desk('accept', t, '--name', 'first', '--test', 'ok')
        self.env['DESK_SYSTEMD_RUN'] = shutil.which('true')
        cmd = [BIN, 'accept', t, '--name', 'second', '--test', 'ok']
        self.desk('run', t, '--no-wait', '--', *cmd)
        self.desk('handoff', t, '--note', '运行中', code=3)
        self.desk('claim', t, '--force', '--session', 'other', code=3)
        self.desk('job-exec', '1', '--', *cmd)
        self.desk('done', t)

    def test_corrupt_or_missing(self):
        for value in ['wrong', 'missing', 'empty']:
            self.desk('accept', self.parent, '--test', value, code=2)
            self.assertIn('error', self.desk('done', self.parent, code=3))

    def test_lock_wait_and_duplicate(self):
        def launch(ident, test):
            proc = subprocess.Popen([BIN, 'accept', ident, '--lock', 'gpu', '--test', test],
                                    cwd=self.root, env=self.env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            self.addCleanup(lambda: proc.wait(timeout=10))
            return proc

        def wait(predicate):
            for _ in range(100):
                if predicate(): return
                time.sleep(.03)
            self.fail('等待验收超时')

        t = self.desk('add', '独立任务')
        self.desk('claim', self.parent)
        a = launch(self.parent, 'wait')
        self.addCleanup((self.root / 'release').touch)
        wait((self.root / 'running').exists)
        self.desk('handoff', self.parent, '--note', '未结束', code=3)
        self.desk('claim', self.parent, '--session', 'other', '--force', code=3)
        self.desk('accept', self.parent, '--test', 'ok', code=3)
        self.desk('run', self.parent, '--', 'build', code=3)
        b = launch(t, 'ok')
        self.addCleanup((self.root / 'release').touch)
        wait(lambda: 'queued' in self.desk('checks', t))
        self.desk('done', t, code=3)
        active = json.loads(self.desk('status', '--json'))['acceptance']
        self.assertEqual([r['status'] for r in active], ['running', 'queued'])
        self.desk('add', '数据库仍然可写')
        (self.root / 'release').touch()
        self.assertEqual(a.wait(timeout=5), 0)
        self.assertEqual(b.wait(timeout=5), 0)
        self.assertGreater(json.loads(self.desk('checks', t, '--json'))['summary']['queue_seconds'], 0)
        self.assertIn('已占 0 个', self.desk('capacity'))

    def test_mcp_and_invalid_options(self):
        args = command_args('desk_add', dict(title='下游', parent=self.parent,
                                            needs=['T-0010','T-0011'], check=['回放']))
        self.assertEqual(args, ['add','下游','--parent',self.parent,'--needs','T-0010',
                                '--needs','T-0011','--check','回放'])
        self.desk('accept', self.parent, '--test', 'ok', '--lock', 'a', '--lock', 'a', code=2)
        self.desk('accept', self.parent, '--test', ' ', code=2)
        self.assertEqual(json.loads(self.desk('checks', '--json'))['runs'], [])
