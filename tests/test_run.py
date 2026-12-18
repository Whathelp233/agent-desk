from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ, DESK_HOME=str(self.root / 'state'),
                        DESK_LOG_ROOT=str(self.root / 'logs'),
                        DESK_NOW='2026-11-25T12:00:00+00:00',
                        DESK_SYSTEMD_RUN=str(self.root / 'systemd-run'),
                        DESK_SYSTEMCTL=str(self.root / 'systemctl'),
                        DESK_NOTIFY_SEND=str(self.root / 'notify'))
        self.script('systemd-run', '''import json, os, subprocess, sys
with open(os.environ['ARGS_FILE'], 'w') as f:
    json.dump(sys.argv[1:], f)
args = sys.argv[1:]
if '--wait' in args:
    sys.exit(subprocess.run(args[args.index('--') + 1:]).returncode)
''')
        self.script('systemctl', "import os\nprint('LoadState=loaded\\nActiveState=' + "
                    "os.environ.get('UNIT_STATE', 'active'))\n")
        self.script('notify', "import json, os, sys\n"
                    "with open(os.environ['NOTIFY_FILE'], 'w') as f:\n"
                    "    json.dump(sys.argv[1:], f, ensure_ascii=False)\n")
        self.env['ARGS_FILE'] = str(self.root / 'args')
        self.env['NOTIFY_FILE'] = str(self.root / 'notification')
        self.ident = self.desk('add', '测试标题', '--project', 'project', '--dir', self.tmp.name)

    def script(self, name, body):
        path = self.root / name
        path.write_text('#!' + sys.executable + '\n' + body)
        path.chmod(0o755)

    def desk(self, *args, code=0):
        result = subprocess.run([sys.executable, BIN, *args], env=self.env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout.strip()

    def query(self, sql):
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            return db.execute(sql).fetchall()

    def test_success_and_arguments(self):
        self.env['DESK_SESSION_ID'] = 'isolated-runner'
        self.desk('claim', self.ident)
        self.desk('run', self.ident, '--name', 'ben.ch', '--mem', '4G', '--',
                  sys.executable, '-c', "print('hello')")
        job = self.query('select unit,log_dir,exit_code,ended_at from jobs')[0]
        self.assertEqual(job[0], 'desk-t-0001-1-ben-ch')
        self.assertEqual(job[2], 0)
        self.assertTrue(job[3])
        self.assertIn('hello', (Path(job[1]) / 'out.log').read_text())
        args = json.loads((self.root / 'args').read_text())
        self.assertIn('MemoryMax=4G', args)
        self.assertIn('DESK_SESSION_ID=isolated-runner', args)
        self.assertIn('DESK_HOME=' + str((self.root / 'state').resolve()), args)
        self.assertFalse((self.root / 'notification').exists())
        self.assertNotIn('恢复前先查', self.desk('show', self.ident))
        self.assertIn('成功', self.desk('jobs', self.ident))

    def test_success_notification_opt_in(self):
        self.desk('run', self.ident, '--notify', '--', 'true')
        self.assertIn('成功', (self.root / 'notification').read_text())

    def test_job_environment(self):
        self.env['UNCHANGED_VARIABLE'] = '原来的环境'
        self.desk('run', self.ident, '--', sys.executable, '-c',
                  "import os; print(os.environ['DESK_JOB_ID']); "
                  "print(os.environ['UNCHANGED_VARIABLE'])")
        job, directory = self.query('select id,log_dir from jobs')[0]
        self.assertEqual((Path(directory) / 'out.log').read_text(),
                         f'{job}\n原来的环境\n')

    def test_failure_and_missing_command(self):
        self.desk('run', self.ident, '--', sys.executable, '-c', 'exit(3)', code=3)
        self.assertIn('失败（退出码 3）', (self.root / 'notification').read_text())
        self.assertIn('恢复前先查', self.desk('show', self.ident))
        self.desk('run', self.ident, '--', '/nonexistent/command', code=127)
        self.assertEqual(self.query('select exit_code from jobs order by id'), [(3,), (127,)])
        self.assertIn(('job-start-failed',), self.query('select kind from events'))

    def test_missing_notification_and_systemd(self):
        self.env['DESK_NOTIFY_SEND'] = str(self.root / 'missing')
        self.desk('run', self.ident, '--notify', '--', sys.executable, '-c', 'pass')
        self.assertIn(('notify-failed',), self.query('select kind from events'))
        self.env['DESK_SYSTEMD_RUN'] = str(self.root / 'missing')
        self.env['DESK_SYSTEMCTL'] = str(self.root / 'missing')
        self.desk('run', self.ident, '--', 'true', code=2)
        self.assertEqual(self.query('select exit_code from jobs order by id'), [(0,), (-1,)])

    def test_sync_stage_and_recovery(self):
        self.desk('report', self.ident, 'waiting')
        out = self.desk('run', self.ident, '--no-wait', '--', 'true')
        self.assertIn('desk-t-0001-1-true', out)
        self.assertIn(str(self.root / 'logs'), out)
        self.assertIn('阶段：running', self.desk('show', self.ident))
        self.assertIn('执行中 1', self.desk('brief', '--cwd', self.tmp.name))
        self.env['UNIT_STATE'] = 'inactive'
        self.env['DESK_NOW'] = '2026-11-25T12:01:00+00:00'
        show = self.desk('show', self.ident)
        self.assertIn('阶段：waiting', show)
        self.assertIn('丢失', show)
        self.assertIn('恢复前先查', show)
        self.assertIn(('job-lost',), self.query('select kind from events'))
        self.assertIn('执行中 0', self.desk('brief', '--cwd', self.tmp.name))

    def test_sync_failure_and_nonzero_launcher(self):
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        self.env['DESK_SYSTEMCTL'] = str(self.root / 'missing')
        self.assertNotIn('丢失', self.desk('show', self.ident))
        self.assertIn(('sync-unknown',), self.query('select kind from events'))
        self.script('systemd-run', 'import sys\nsys.exit(1)\n')
        self.desk('run', self.ident, '--', 'true', code=1)
        self.assertEqual(self.query('select exit_code from jobs order by id'), [(None,), (None,)])
        self.assertEqual(self.query('select ended_at from jobs order by id'), [(None,), (None,)])

    def test_notification_nonzero(self):
        self.script('notify', 'import sys\nsys.exit(1)\n')
        self.desk('run', self.ident, '--', sys.executable, '-c', 'exit(3)', code=3)
        self.assertIn(('notify-failed',), self.query('select kind from events'))

    def test_closed_and_missing_ticket(self):
        self.desk('done', self.ident)
        self.desk('run', self.ident, '--', 'true', code=3)
        self.desk('run', 'T-9999', '--', 'true', code=4)
