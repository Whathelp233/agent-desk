from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from test_run import RunTest

ROOT = Path(__file__).resolve().parents[1]


class WatchTest(RunTest):
    def queued_job(self, holder=True):
        self.desk('run', self.ident, '--name', 'queued', '--no-wait', '--', 'true')
        job = self.query('select max(id) from jobs')[0][0]
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute("update jobs set waiting_lock='sim' where id=?", (job,))
            # 用单步事件格式验证新事件和旧的整任务事件都能读取。
            db.execute('insert into events(ts,ticket_id,kind,text) values(?,?,?,?)',
                       (self.env['DESK_NOW'], self.ident, 'lock-wait', f'{job} sim 单步'))
        if holder:
            owner = self.desk('add', '占用标题', '--project', 'project', '--dir', self.tmp.name)
            self.desk('run', owner, '--name', 'compile', '--no-wait', '--', 'true')
            owner_job = self.query('select max(id) from jobs')[0][0]
            directory = self.root / 'state/locks'
            directory.mkdir()
            (directory / 'sim.0.holder').write_text(json.dumps({
                'pid': os.getpid(), 'since': '2026-11-25T11:50:00+00:00',
                'job': owner_job, 'ticket': owner, 'job_name': 'compile',
                'step': False, 'command': 'true',
            }))
        return job

    def test_queue_threshold_notification_and_new_episode(self):
        job = self.queued_job()
        self.env['DESK_NOW'] = '2026-11-25T12:30:00+00:00'
        self.assertIn('排队过久 0 件', self.desk('watch'))
        self.assertFalse((self.root / 'notification').exists())
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        self.assertIn('排队过久 1 件', self.desk('watch'))
        self.assertEqual(json.loads((self.root / 'notification').read_text()),
                         ['测试标题', '排队 31 分钟等 sim：被「占用标题」的 compile 占着 41 分钟'])
        self.assertIn('排队过久 0 件', self.desk('watch'))
        self.assertEqual(self.query("select count(*) from events where kind='queue-long'"),
                         [(1,)])
        # 即使测试时钟相同，新的一次 lock-wait 也有独立的通知资格。
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute('insert into events(ts,ticket_id,kind,text) values(?,?,?,?)',
                       ('2026-11-25T12:31:00+00:00', self.ident, 'lock-wait',
                        f'{job} sim 单步'))
        self.env['DESK_NOW'] = '2026-11-25T12:37:00+00:00'
        self.assertIn('排队过久 1 件', self.desk('watch', '--queue-min', '5'))
        self.assertEqual(self.query("select count(*) from events where kind='queue-long'"),
                         [(2,)])
        self.assertEqual(json.loads(self.desk('status', '--json'))['queued'][0]['since'],
                         '2026-11-25T12:31:00+00:00')
        self.desk('watch', '--queue-min', '0', code=2)

    def test_queue_missing_holder_notice(self):
        self.queued_job(holder=False)
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        self.assertIn('排队过久 1 件', self.desk('watch'))
        self.assertEqual(json.loads((self.root / 'notification').read_text()),
                         ['测试标题', '排队 31 分钟等 sim，查不到占用者'])
        self.assertIn('排队过久 0 件', self.desk('watch'))
        state = json.loads(self.desk('status', '--json'))['queued'][0]
        self.assertEqual(state, {'ticket': self.ident, 'title': '测试标题', 'name': 'queued',
                                 'lock': 'sim', 'minutes': 31,
                                 'since': '2026-11-25T12:00:00+00:00', 'held_by': []})
        self.assertIn('测试标题（等 sim）', self.desk('status'))

    def test_queue_status_holder_metadata(self):
        self.queued_job()
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        state = json.loads(self.desk('status', '--json'))['queued'][0]
        self.assertEqual(state['held_by'], [{
            'job': 2, 'ticket': 'T-0002', 'title': '占用标题', 'name': 'compile',
            'pid': os.getpid(), 'since': '2026-11-25T11:50:00+00:00',
            'minutes': 41, 'step': False,
        }])
        self.assertIn('测试标题（等 sim，被 T-0002「占用标题」的 compile 占着 41 分钟）',
                      self.desk('status'))
        path = self.root / 'state/locks/sim.0.holder'
        holder = json.loads(path.read_text())
        holder.update(job=None, ticket=None, job_name=None, step=True)
        path.write_text(json.dumps(holder))
        state = json.loads(self.desk('status', '--json'))['queued'][0]
        self.assertEqual(state['held_by'][0], {
            'job': None, 'ticket': None, 'title': None, 'name': None, 'pid': os.getpid(),
            'since': '2026-11-25T11:50:00+00:00', 'minutes': 41, 'step': True,
        })
        self.assertIn(f'测试标题（等 sim，被进程 {os.getpid()} 占着 41 分钟）',
                      self.desk('status'))
        self.assertIn('排队过久 1 件', self.desk('watch'))
        self.assertEqual(json.loads((self.root / 'notification').read_text()),
                         ['测试标题', f'排队 31 分钟等 sim：被进程 {os.getpid()} 占着 41 分钟'])

    def test_stall_dedup_recovery_and_override(self):
        self.desk('run', self.ident, '--no-wait', '--stall-min', '10', '--', 'true')
        log_dir = Path(self.query('select log_dir from jobs')[0][0])
        log = log_dir / 'out.log'
        log.write_text('输出')
        def modified(value):
            timestamp = datetime.fromisoformat(value).timestamp()
            os.utime(log, (timestamp, timestamp))
        modified('2026-11-25T12:00:00+00:00')
        self.env['DESK_NOW'] = '2026-11-25T12:11:00+00:00'
        self.assertIn('卡住 1 件', self.desk('watch'))
        self.assertIn('卡住 0 件', self.desk('watch'))
        self.assertEqual(json.loads((self.root / 'notification').read_text())[0], '测试标题')
        state = json.loads(self.desk('status', '--json'))
        self.assertEqual(state['stalled'][0]['minutes'], 11)
        self.assertEqual(set(state['running'][0]), {'ticket', 'title', 'name', 'minutes'})
        modified('2026-11-25T12:12:00+00:00')
        self.env['DESK_NOW'] = '2026-11-25T12:23:00+00:00'
        self.assertIn('卡住 1 件', self.desk('watch'))
        self.assertEqual(self.query("select count(*) from events where kind='job-stall'"), [(2,)])

    def test_idle_and_lost_and_handled(self):
        self.desk('focus', 'project')
        self.desk('claim', self.ident)
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        self.assertIn('没人做 1 件', self.desk('watch'))
        self.assertIn('没人做 0 件', self.desk('watch'))
        self.assertIn('标着在做', self.desk('brief', '--cwd', self.root.as_posix()))
        self.desk('log', self.ident, '继续')
        self.env['DESK_NOW'] = '2026-11-25T13:02:00+00:00'
        self.assertIn('没人做 1 件', self.desk('watch'))
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        self.env['UNIT_STATE'] = 'inactive'
        self.env['DESK_NOW'] = '2026-11-25T13:03:00+00:00'
        self.assertIn('丢失 1 件', self.desk('watch'))
        notice = json.loads((self.root / 'notification').read_text())
        self.assertEqual(notice[0], '测试标题')
        self.assertIn('进程不在了', notice[1])
        state = json.loads(self.desk('status', '--json'))
        self.assertIsNone(state['failed'][0]['exit_code'])
        self.assertIn('后台任务丢失', self.desk('brief', '--cwd', self.root.as_posix()))
        self.desk('log', self.ident, '已处理')
        self.assertEqual(json.loads(self.desk('status', '--json'))['failed'], [])

    def test_failure_brief_and_other_counts(self):
        self.desk('run', self.ident, '--', sys.executable, '-c', 'exit(3)', code=3)
        self.desk('focus', 'project')
        self.assertIn('后台任务失败（退出码 3）', self.desk('brief'))
        self.desk('focus', 'other')
        self.assertIn('1 失败', self.desk('brief'))
        self.desk('report', self.ident, 'progress')
        self.assertEqual(json.loads(self.desk('status', '--json'))['failed'], [])

    def test_other_project_counts_and_stall_brief(self):
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        log_dir = Path(self.query('select log_dir from jobs')[0][0])
        log = log_dir / 'out.log'
        log.write_text('输出')
        old = datetime.fromisoformat('2026-11-25T12:00:00+00:00').timestamp()
        os.utime(log, (old, old))
        other = self.desk('add', '认领', '--project', 'project', '--dir', self.tmp.name)
        self.desk('claim', other)
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        self.desk('focus', 'project')
        brief = self.desk('brief')
        self.assertIn('后台任务 31 分钟没有新输出', brief)
        self.assertIn('标着在做，但 31 分钟没有动静', brief)
        self.desk('focus', 'other')
        brief = self.desk('brief')
        self.assertIn('1 卡住', brief)
        self.assertIn('1 没人做', brief)

    def test_missing_database_and_failed_launcher_notice(self):
        self.env['DESK_HOME'] = str(self.root / 'empty')
        self.assertEqual(self.desk('watch'), '')
        self.assertFalse((self.root / 'empty').exists())
        self.env['DESK_HOME'] = str(self.root / 'state')
        self.env['DESK_SYSTEMD_RUN'] = str(self.root / 'missing')
        self.desk('run', self.ident, '--', 'true', code=2)
        notice = json.loads((self.root / 'notification').read_text())
        self.assertEqual(notice[0], '测试标题')
        self.assertIn('启动失败', notice[1])

    def test_unclaimed_answer_lifecycle(self):
        self.desk('ask', self.ident, '问题', '--rec', '推荐')
        self.desk('answer', self.ident, '旧回答')
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        self.assertEqual(json.loads(self.desk('status', '--json'))['unclaimed'], [])
        self.assertIn('没人接手 0 件', self.desk('watch'))
        self.assertFalse((self.root / 'notification').exists())
        self.assertEqual(self.query("select value from kv where key='answer_watch_since'"),
                         [('2026-11-25T12:31:00+00:00',)])
        self.env['DESK_NOW'] = '2026-11-25T13:02:00+00:00'
        self.assertEqual(json.loads(self.desk('status', '--json'))['unclaimed'], [])
        self.desk('ask', self.ident, '新问题', '--rec', '推荐')
        self.desk('answer', self.ident, '新回答')
        self.env['DESK_NOW'] = '2026-11-25T13:32:00+00:00'
        self.assertEqual(json.loads(self.desk('status', '--json'))['unclaimed'], [])
        self.env['DESK_NOW'] = '2026-11-25T13:33:00+00:00'
        state = json.loads(self.desk('status', '--json'))
        self.assertEqual(state['unclaimed'], [
            {'ticket': self.ident, 'title': '测试标题', 'minutes': 31}])
        self.assertIn('没人接手 1 件', self.desk('status'))
        self.desk('focus', 'project')
        self.assertIn('待处理 · 31 分钟没人接手', self.desk('brief'))
        self.desk('focus', 'other')
        self.assertIn('project 1 件（1 已答）', self.desk('brief'))
        self.assertIn('没人接手 1 件', self.desk('watch'))
        self.assertEqual(json.loads((self.root / 'notification').read_text()),
                         ['测试标题', '已答 31 分钟，还没人接手'])
        self.assertIn('没人接手 0 件', self.desk('watch'))
        question_id = self.query('select max(id) from questions')[0][0]
        self.assertEqual(self.query("select text from events where kind='answer-unclaimed'"),
                         [(str(question_id),)])
        self.desk('claim', self.ident)
        self.assertEqual(json.loads(self.desk('status', '--json'))['unclaimed'], [])
        self.assertNotIn('分钟没人接手', self.desk('brief'))

    def test_unclaimed_custom_threshold_and_baseline_boundary(self):
        self.desk('watch')
        self.desk('ask', self.ident, '问题', '--rec', '推荐')
        self.desk('answer', self.ident, '回答')
        self.env['DESK_NOW'] = '2026-11-25T12:06:00+00:00'
        self.assertIn('没人接手 1 件', self.desk('watch', '--answer-min', '5'))
        self.assertEqual(json.loads(self.desk('status', '--json'))['unclaimed'], [])
        self.desk('watch', '--answer-min', '0', code=2)

    def test_old_database_migration(self):
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute('alter table jobs drop column stall_min')
        self.desk('run', self.ident, '--no-wait', '--stall-min', '7', '--', 'true')
        self.assertEqual(self.query('select stall_min from jobs'), [(7,)])

    def heartbeat(self, session, name, age_minutes):
        directory = self.root / 'state/activity' / session
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_text('worker\n')
        now = datetime.fromisoformat(self.env['DESK_NOW']).timestamp()
        os.utime(path, (now - age_minutes * 60, now - age_minutes * 60))

    def test_claim_activity_and_default(self):
        self.desk('claim', self.ident, '--session', 's')
        self.env['DESK_NOW'] = '2026-11-25T12:31:00+00:00'
        self.heartbeat('s', 'main', 1)
        self.assertIn('没人做 0 件', self.desk('watch'))
        self.desk('claim', self.ident, '--session', 'default', '--force')
        self.heartbeat('default', 'main', 0)
        self.env['DESK_NOW'] = '2026-11-25T13:02:00+00:00'
        self.heartbeat('default', 'main', 0)
        self.assertIn('没人做 1 件', self.desk('watch'))

    def test_stall_status_title_and_dedup(self):
        self.desk('claim', self.ident, '--session', 's')
        self.heartbeat('s', 'agent-a', 21)
        status = json.loads(self.desk('status', '--json'))
        self.assertEqual(status['subagents'], [{'session': 's', 'agent_id': 'a',
                         'agent_type': 'worker', 'idle_minutes': 21, 'stalled': True}])
        self.assertIn('会话内子代理 1 个（可能卡住 1 个）', self.desk('status'))
        self.assertIn('子代理卡住 1 件', self.desk('watch'))
        self.assertEqual(json.loads((self.root / 'notification').read_text()),
                         ['测试标题', '会话内子代理（worker）21 分钟没有动作，可能卡住'])
        self.assertIn('子代理卡住 0 件', self.desk('watch'))
        self.heartbeat('other', 'agent-b', 6)
        self.assertIn('子代理卡住 1 件', self.desk('watch', '--subagent-stall-min', '5'))
        self.assertEqual(json.loads((self.root / 'notification').read_text())[0],
                         'desk：会话内子代理')

class InstallerTest(unittest.TestCase):
    def test_install(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as temp:
            root = Path(temp)
            fake = root / 'systemctl'
            fake.write_text('#!' + sys.executable + '\nimport sys, os\n'
                            "with open(os.environ['CALLS'], 'a') as f:\n"
                            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n")
            fake.chmod(0o755)
            env = dict(os.environ, HOME=temp, DESK_BIN=str(root / 'desk'),
                       DESK_SYSTEMCTL=str(fake), CALLS=str(root / 'calls'))
            command = [sys.executable, str(ROOT / 'tools/install_watch.py')]
            subprocess.run(command, env=env, check=True, capture_output=True)
            directory = root / '.config/systemd/user'
            self.assertFalse(directory.exists())
            subprocess.run(command + ['--apply'], env=env, check=True, capture_output=True)
            service = directory / 'desk-watch.service'
            timer = directory / 'desk-watch.timer'
            self.assertIn('ExecStart=' + str((root / 'desk').resolve()) + ' watch', service.read_text())
            self.assertIn('DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus', service.read_text())
            self.assertIn('OnUnitActiveSec=5min', timer.read_text())
            self.assertIn('Persistent=true', timer.read_text())
            before = (service.stat().st_mtime_ns, timer.stat().st_mtime_ns)
            subprocess.run(command + ['--apply'], env=env, check=True, capture_output=True)
            self.assertEqual(before, (service.stat().st_mtime_ns, timer.stat().st_mtime_ns))
            self.assertEqual((root / 'calls').read_text().splitlines(),
                             ['--user daemon-reload', '--user enable --now desk-watch.timer'] * 2)
