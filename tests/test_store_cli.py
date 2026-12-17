import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, DESK_HOME=self.tmp.name + '/state',
                        DESK_NOW='2026-11-25T12:00:00+00:00')

    def run_desk(self, *args, code=0):
        process = subprocess.run(
            [sys.executable, BIN, *args], env=self.env, capture_output=True, text=True
        )
        self.assertEqual(process.returncode, code, process.stderr)
        return process.stdout.strip()

    def test_ticket_lifecycle(self):
        subprocess.run(['git', 'init', '-q', self.tmp.name], check=True)
        subprocess.run([
            'git', '-C', self.tmp.name, '-c', 'user.name=test', '-c',
            'user.email=test@example.com', 'commit', '--allow-empty', '-qm', 'init',
        ], check=True)
        ident = self.run_desk('add', '标题', '--dir', self.tmp.name)
        self.assertEqual(ident, 'T-0001')
        db = sqlite3.connect(self.env['DESK_HOME'] + '/desk.db')
        self.addCleanup(db.close)
        self.assertTrue(db.execute('select start_commit from tickets').fetchone()[0])
        self.run_desk('ask', ident, '问题一', '--rec', '是')
        self.run_desk('ask', ident, '问题二', '--rec', '否')
        self.assertEqual(db.execute('select answer from questions order by id').fetchone()[0],
                         '(被新问题替换)')
        self.run_desk('answer', ident, '否')
        self.run_desk('answer', ident, '否', code=3)
        self.run_desk('claim', ident, '--session', 'a')
        self.run_desk('claim', ident, '--session', 'a')
        self.run_desk('claim', ident, '--session', 'b', code=3)
        self.run_desk('claim', ident, '--session', 'b', '--force')
        self.env['DESK_NOW'] = '2026-11-25T15:00:00+00:00'
        self.run_desk('claim', ident, '--session', 'c')
        self.run_desk('report', ident, 'progress', code=3)
        self.env['DESK_SESSION_ID'] = 'c'
        self.run_desk('report', ident, 'blocked', '--note', '等')
        self.run_desk('report', ident, 'progress')
        self.assertIn('running', self.run_desk('show', ident))
        self.run_desk('release', ident)
        self.run_desk('log', ident, '日志')
        self.run_desk('done', ident)
        self.run_desk('done', ident, code=3)
        self.run_desk('show', 'T-9999', code=4)
        kinds = [row[0] for row in db.execute('select kind from events')]
        for kind in ['add', 'ask', 'answer', 'claim', 'report', 'release', 'log', 'done']:
            self.assertIn(kind, kinds)

    def test_projects_focus_holds(self):
        self.run_desk('project', 'add', 'p', self.tmp.name)
        self.assertIn('p', self.run_desk('project', 'list'))
        self.run_desk('focus', 'p')
        self.run_desk('focus', '--clear')
        self.run_desk('park', 'p', '--until', '2026-12-01')
        self.run_desk('unpark', 'p')
        self.run_desk('hold', 'add', 'h', '--name', '设备', '--host', 'host', '--reason', '禁止')
        self.assertIn('生效', self.run_desk('hold', 'list'))
        self.run_desk('hold', 'lift', 'h', '--for', '2h')
        self.run_desk('hold', 'on', 'h')
        self.run_desk('hold', 'lift', 'missing', code=4)

    def test_edit_ticket(self):
        ident = self.run_desk('add', '旧标题', '--project', '旧项目')
        self.run_desk('edit', ident, code=2)
        self.run_desk('edit', 'T-9999', '--title', '新标题', code=4)
        self.run_desk('edit', ident, '--title', '新标题')
        self.assertIn('标题：新标题', self.run_desk('show', ident))
        self.run_desk('done', ident)
        self.run_desk('edit', ident, '--title', '最终标题', '--project', '新项目')
        shown = self.run_desk('show', ident)
        self.assertIn('标题：最终标题', shown)
        self.assertIn('项目：新项目', shown)
        db = sqlite3.connect(self.env['DESK_HOME'] + '/desk.db')
        self.addCleanup(db.close)
        events = db.execute(
            "select text from events where ticket_id=? and kind='edit' order by id", (ident,)
        ).fetchall()
        self.assertEqual(events, [('title: 旧标题→新标题',),
                                  ('title: 新标题→最终标题；project: 旧项目→新项目',)])

    def test_drop_requires_reason_and_records_it(self):
        ident = self.run_desk('add', '丢弃测试')
        self.run_desk('drop', ident, code=2)
        self.run_desk('drop', ident, '--reason', '不再需要')
        self.run_desk('drop', ident, '--reason', '重复', code=3)
        db = sqlite3.connect(self.env['DESK_HOME'] + '/desk.db')
        self.addCleanup(db.close)
        self.assertEqual(db.execute('select end_kind,end_note from tickets').fetchone(),
                         ('dropped', '不再需要'))
        self.assertIn('drop', [r[0] for r in db.execute('select kind from events')])

    def test_list_stage_order_all_and_dependency_title(self):
        ids = [self.run_desk('add', title) for title in
               ['空闲', '等待', '运行', '受阻', '验收', '提问', '完成', '丢弃']]
        self.run_desk('report', ids[1], 'waiting')
        self.run_desk('claim', ids[2])
        self.run_desk('report', ids[3], 'blocked')
        self.run_desk('report', ids[4], 'ready')
        self.run_desk('ask', ids[5], '问题', '--rec', '推荐')
        self.run_desk('done', ids[6])
        self.run_desk('drop', ids[7], '--reason', '无用')
        lines = self.run_desk('list').splitlines()
        self.assertEqual([line.split()[0] for line in lines],
                         ['ask', 'review', 'blocked', 'running', 'waiting', 'idle'])
        lines = self.run_desk('list', '--all').splitlines()
        self.assertEqual([line.split()[0] for line in lines],
                         ['ask', 'review', 'blocked', 'running', 'waiting', 'idle',
                          'done', 'dropped'])
        self.assertIn('阶段：waiting', self.run_desk('show', ids[1]))
        child = self.run_desk('add', '下游', '--after', ids[0])
        self.assertIn(f'依赖：{ids[0]}（空闲）', self.run_desk('show', child))


class AnsweredAndAsksTest(CliTest):
    def test_answered_lifecycle(self):
        ident = self.run_desk('add', '标题', '--project', 'p')
        self.run_desk('report', ident, 'ready')
        self.run_desk('ask', ident, '问题', '--rec', '推荐')
        self.env['DESK_NOW'] = '2026-11-25T12:01:00+00:00'
        self.run_desk('answer', ident, '答案')
        self.assertIn('已答待处理', self.run_desk('list'))
        self.run_desk('claim', ident, '--ttl', '1h')
        self.assertIn('running', self.run_desk('show', ident))
        self.env['DESK_NOW'] = '2026-11-25T13:02:00+00:00'
        self.assertIn('answered', self.run_desk('show', ident))
        self.run_desk('report', ident, 'ready')
        self.assertIn('review', self.run_desk('show', ident))
        self.run_desk('done', ident)
        self.assertIn('done', self.run_desk('show', ident))

    def test_asks_order_focus_park_and_project(self):
        import json
        self.assertEqual(self.run_desk('asks', '--json'), '[]')
        self.assertFalse(os.path.exists(self.env['DESK_HOME']))
        for project in ('other', 'main', 'parked'):
            ident = self.run_desk('add', project, '--project', project)
            self.run_desk('ask', ident, '问题', '--rec', '是', '--opt', '否')
            self.env['DESK_NOW'] = f'2026-11-25T12:0{int(ident[-1])}:00+00:00'
        self.run_desk('focus', 'main')
        self.run_desk('park', 'parked', '--until', '2026-12-01')
        rows = json.loads(self.run_desk('asks', '--json', '--cwd', self.tmp.name))
        self.assertEqual([row['project'] for row in rows], ['main', 'other'])
        self.assertEqual(set(rows[0]), {'id', 'title', 'project', 'question', 'rec',
                                       'options', 'asked_at'})
        self.assertEqual(rows[0]['options'], ['否'])
        rows = json.loads(self.run_desk('asks', '--json', '--project', 'parked'))
        self.assertEqual([row['project'] for row in rows], ['parked'])
        self.assertIn('问题', self.run_desk('asks', '--project', 'parked'))
