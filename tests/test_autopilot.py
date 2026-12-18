from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from desk.autopilot import STOP_WORDS, hard_stop, until_time

BIN = Path(__file__).resolve().parents[1] / 'bin/desk'


class AutopilotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        notify = self.root / 'notify'
        notify.write_text('#!' + sys.executable + '\nimport sys\nfrom pathlib import Path\n'
                          'path = Path(sys.argv[0] + ".log")\n'
                          'path.open("a").write(" ".join(sys.argv[1:]) + "\\n")\n')
        notify.chmod(0o755)
        self.env = dict(os.environ, DESK_HOME=str(self.root / 'state'),
                        DESK_LOG_ROOT=str(self.root / 'logs'), DESK_NOTIFY_SEND=str(notify),
                        DESK_SYSTEMCTL=str(self.root / 'missing'),
                        DESK_NOW='2026-11-25T12:00:00+00:00', TZ='UTC')
        for name in ('DESK_SESSION_ID', 'CODEX_THREAD_ID', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_SESSION_ID', 'CODEX_SESSION_ID'):
            self.env.pop(name, None)
        self.ident = self.desk('add', '做事', '--project', 'p', '--dir', str(self.root))
        self.desk('project', 'add', 'p', str(self.root))

    def desk(self, *args, raw='', code=0):
        result = subprocess.run([sys.executable, str(BIN), *args], input=raw, env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout.strip()

    def hook(self, **extra):
        return self.desk('hook', 'stop', raw=json.dumps(
            {'session_id': 's', 'cwd': str(self.root), **extra}))

    def sql(self, query):
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            return db.execute(query).fetchall()

    def test_migration_and_manual_off_report(self):
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute('ALTER TABLE questions RENAME TO old_questions')
            db.execute('CREATE TABLE questions(id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL, '
                       'text TEXT NOT NULL, rec TEXT NOT NULL, options_json TEXT NOT NULL, '
                       'asked_at TEXT NOT NULL, answered_at TEXT, answer TEXT)')
            db.execute('DROP TABLE old_questions')
        self.desk('autopilot', 'on')
        self.desk('ask', self.ident, '决定', '--rec', '是')
        finished = self.desk('add', '完成工作', '--project', 'p', '--dir', str(self.root))
        self.desk('done', finished)
        blocked = self.desk('add', '受阻工作', '--project', 'p', '--dir', str(self.root))
        self.desk('report', blocked, 'blocked', '--note', '缺材料')
        path = Path(self.desk('autopilot', 'off'))
        report = path.read_text()
        self.assertIn('完成工作', report)
        self.assertIn('缺材料', report)
        self.assertIn('日志目录：无', report)
        self.assertFalse(json.loads(self.desk('autopilot', 'status', '--json'))['on'])
        self.assertEqual(self.sql('select auto,confirmed from questions'), [(1, 0)])

    def test_progress_resets_stuck_and_other_claim_excluded(self):
        self.desk('autopilot', 'on')
        self.desk('ask', self.ident, '问题', '--rec', '好')
        self.desk('claim', self.ident, '--session', 'another')
        self.assertEqual(self.hook(), '')
        self.desk('release', self.ident, code=3)
        self.env['DESK_SESSION_ID'] = 'another'
        self.desk('release', self.ident)
        del self.env['DESK_SESSION_ID']
        for _ in range(3):
            self.assertIn('block', self.hook())
        self.desk('log', self.ident, '已有进展')
        self.assertIn('block', self.hook())
        self.assertNotIn(('auto-stuck',), self.sql('select kind from events'))

    def test_session_environment_priority_for_claim_and_actor(self):
        cases = [
            ({'CLAUDE_CODE_SESSION_ID': 'claude-code', 'CLAUDE_SESSION_ID': 'claude',
              'CODEX_SESSION_ID': 'codex'}, 'claude-code'),
            ({'CLAUDE_SESSION_ID': 'claude', 'CODEX_SESSION_ID': 'codex'}, 'claude'),
            ({'CODEX_SESSION_ID': 'codex'}, 'codex'),
            ({}, 'default'),
        ]
        for variables, expected in cases:
            with self.subTest(expected=expected):
                for name in ('CLAUDE_CODE_SESSION_ID', 'CLAUDE_SESSION_ID',
                             'CODEX_SESSION_ID'):
                    self.env.pop(name, None)
                self.env.update(variables)
                self.desk('claim', self.ident, '--force')
                self.assertEqual(self.sql('select claim_session from tickets'), [(expected,)])
                self.assertEqual(self.sql("select actor from events where kind='claim' "
                                          'order by id desc limit 1'), [(expected,)])

    def test_default_claim_compatibility_for_work_and_jobs(self):
        self.desk('autopilot', 'on')
        self.desk('claim', self.ident, '--session', 'default')
        self.assertIn(self.ident, json.loads(self.hook())['reason'])
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute('insert into jobs(ticket_id,name,started_at) values(?,?,?)',
                       (self.ident, 'task', self.env['DESK_NOW']))
        self.assertEqual(self.hook(), '')

    def test_only_next_ticket_accumulates_prompts(self):
        self.desk('autopilot', 'on')
        tickets = [self.ident]
        for title in ('第二件', '第三件', '第四件'):
            tickets.append(self.desk('add', title, '--project', 'p', '--dir', str(self.root)))
        for ticket in tickets:
            self.desk('ask', ticket, '问题', '--rec', '好')
        self.desk('claim', tickets[1], '--session', 's')
        for _ in range(3):
            reason = json.loads(self.hook())['reason']
            self.assertIn(f'下一件 {tickets[1]}「第二件」', reason)
            self.assertIn('其后还有 3 件：', reason)
            self.assertIn(tickets[0], reason)
            self.assertIn(tickets[2], reason)
            self.assertNotIn(tickets[3], reason)
        self.assertEqual(self.sql("select ticket_id,count(*) from events "
                                  "where kind='auto-continue' group by ticket_id"),
                         [(tickets[1], 3)])
        reason = json.loads(self.hook())['reason']
        self.assertIn(f'下一件 {tickets[0]}', reason)
        self.assertEqual(self.sql("select ticket_id from events where kind='auto-stuck'"),
                         [(tickets[1],)])
        self.assertEqual(self.sql("select ticket_id,count(*) from events "
                                  "where kind='auto-continue' group by ticket_id "
                                  "order by ticket_id"),
                         [(tickets[0], 1), (tickets[1], 3)])
        self.assertNotIn(('blocked',), self.sql(
            f"select report_state from tickets where id='{tickets[2]}'"))

    def test_until(self):
        # Keep the reference instant and the local clock in the same timezone.
        now = datetime(2026, 1, 2, 12, 0).astimezone()
        self.assertEqual(until_time('11:30', now), datetime(2026, 1, 3, 11, 30).astimezone())
        self.assertEqual(until_time('13:30', now), datetime(2026, 1, 2, 13, 30).astimezone())
        self.assertEqual(until_time(None, now), datetime(2026, 1, 3, 8).astimezone())
        self.assertEqual(until_time('2026-01-04T10:00:00+00:00', now),
                         datetime(2026, 1, 4, 10, tzinfo=timezone.utc))

    def test_ask_confirm_reanswer_and_status(self):
        self.assertEqual(self.desk('ask', self.ident, '先做什么', '--rec', '检查'), '')
        self.desk('autopilot', 'on', '--until', '13:00', '--project', 'p')
        out = self.desk('ask', self.ident, '先做什么', '--rec', '检查', '--opt', '其他')
        self.assertIn('已按推荐回答「检查」', out)
        auto = json.loads(self.desk('autos', '--json'))[0]
        self.assertEqual(auto['options'], ['其他'])
        self.assertTrue(json.loads(self.desk('status', '--json'))['autopilot']['on'])
        self.assertIn('自动档开到 13:00', self.desk('brief', '--cwd', str(self.root)))
        self.desk('reanswer', str(auto['qid']), '重新检查')
        self.assertEqual(json.loads(self.desk('autos', '--json')), [])
        self.assertIn('阶段：answered', self.desk('show', self.ident))
        self.assertIn(('auto-overturned',), self.sql('select kind from events'))
        self.desk('ask', self.ident, '继续吗', '--rec', '好')
        auto = json.loads(self.desk('autos', '--json'))[0]
        self.desk('confirm-auto', str(auto['qid']))
        self.assertEqual(json.loads(self.desk('autos', '--json')), [])

    def test_hard_stops(self):
        for word in STOP_WORDS:
            self.assertEqual(hard_stop('普通问题', word.swapcase(), [], []), word)
        self.desk('autopilot', 'on')
        self.assertIn('硬停点（push）', self.desk('ask', self.ident, '问题', '--rec', '好',
                                               '--stop', 'push'))
        self.assertIn('硬停点（删除）', self.desk('ask', self.ident, '问题', '--rec', '好',
                                               '--opt', '删除文件'))
        self.assertEqual(json.loads(self.desk('autos', '--json')), [])

    def test_stop_branches_and_stuck(self):
        self.assertEqual(self.hook(), '')
        self.desk('autopilot', 'on', '--project', 'other')
        self.assertEqual(self.hook(), '')
        self.desk('autopilot', 'on', '--project', 'p')
        self.assertEqual(self.hook(), '')
        self.desk('ask', self.ident, '问题', '--rec', '好')
        for extra in ({}, {'stop_hook_active': True}, {'stop_hook_active': False}):
            result = json.loads(self.hook(**extra))
            self.assertEqual(result['decision'], 'block')
            self.assertIn(self.ident, result['reason'])
        self.assertEqual(self.hook(), '')
        self.assertIn('阶段：blocked', self.desk('show', self.ident))
        self.assertIn(('auto-stuck',), self.sql('select kind from events'))
        self.assertEqual(self.desk('hook', 'stop', raw='{'), '')

    def test_limit_and_running_job(self):
        self.desk('autopilot', 'on', '--max-continues', '1')
        self.desk('ask', self.ident, '问题', '--rec', '好')
        self.desk('claim', self.ident, '--session', 's')
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute("insert into jobs(ticket_id,name,started_at) values(?,?,?)",
                       (self.ident, 'task', self.env['DESK_NOW']))
        self.assertEqual(self.hook(), '')
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute("update jobs set ended_at='2026-11-25T12:00:00+00:00'")
        self.assertIn('block', self.hook())
        self.assertEqual(self.hook(), '')
        self.assertIn(('auto-limit',), self.sql('select kind from events'))

    def test_report_expiry_once(self):
        self.desk('autopilot', 'on', '--until', '12:01')
        self.desk('ask', self.ident, '问题', '--rec', '好')
        hard = self.desk('add', '危险', '--project', 'p', '--dir', str(self.root))
        self.desk('ask', hard, '推送吗', '--rec', '是')
        self.env['DESK_NOW'] = '2026-11-25T12:02:00+00:00'
        self.assertFalse(json.loads(self.desk('status', '--json'))['autopilot']['on'])
        self.assertEqual(self.hook(), '')
        self.desk('watch')
        self.desk('watch')
        reports = list((self.root / 'logs/reports').glob('*.md'))
        self.assertEqual(len(reports), 1)
        report = reports[0].read_text()
        self.assertIn('采用：好', report)
        self.assertIn('推送吗', report)
        notification = (self.root / 'notify.log').read_text()
        self.assertEqual(notification.count('desk 夜间报告'), 1)
        self.assertIn('自动决定 1，待你回答 1', notification)
        self.assertIn('夜间报告：', self.desk('brief', '--cwd', str(self.root)))

    def test_background_and_heartbeats(self):
        self.desk('autopilot', 'on')
        self.desk('ask', self.ident, '问题', '--rec', '好')
        self.assertEqual(self.hook(background_tasks=[{'status': 'running'}]), '')
        self.assertEqual(self.sql("select count(*) from events where kind='auto-continue'"), [(0,)])
        self.assertIn('block', self.hook())
        path = self.root / 'state/activity/s/main'
        path.parent.mkdir(parents=True)
        for minute in range(1, 5):
            self.env['DESK_NOW'] = f'2026-11-25T12:0{minute}:00+00:00'
            path.touch()
            timestamp = datetime.fromisoformat(self.env['DESK_NOW']).timestamp() - 1
            os.utime(path, (timestamp, timestamp))
            self.assertIn('block', self.hook())
        self.assertEqual(self.sql("select count(*) from events where kind='auto-progress'"), [(4,)])
        self.assertEqual(self.sql("select count(*) from events where kind='auto-stuck'"), [(0,)])

if __name__ == '__main__':
    unittest.main()
