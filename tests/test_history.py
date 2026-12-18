from contextlib import closing
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from desk.store import connect

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, DESK_HOME=self.tmp.name + '/state',
                        DESK_NOW='2026-11-30T12:00:00+00:00', TZ='Asia/Singapore',
                        TMPDIR=self.tmp.name)

    def run_desk(self, *args, code=0):
        process = subprocess.run([sys.executable, BIN, *args], env=self.env,
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, code, process.stderr)
        return process.stdout.strip() if code == 0 else process.stderr.strip()

    def ticket(self, number, ended_at, kind='done', project='项目'):
        ident = f'T-{number:04d}'
        with mock.patch.dict(os.environ, self.env):
            with closing(connect()) as db, db:
                db.execute(
                    'INSERT INTO tickets(id,title,project,dir,created_at,ended_at,end_kind) '
                    'VALUES(?,?,?,?,?,?,?)',
                    (ident, f'标题 {number}', project, self.tmp.name,
                     '2026-11-01T00:00:00+00:00', ended_at, kind),
                )
        return ident

    def many_tickets(self, count=23):
        for number in range(1, count + 1):
            self.ticket(number, f'2026-11-{number:02d}T12:00:00+00:00')

    def test_only_ended_order_labels_and_local_date(self):
        self.ticket(1, None, None)
        self.ticket(2, '2026-11-25T23:30:00+00:00')
        self.ticket(3, '2026-11-24T12:00:00+00:00', 'dropped')
        self.ticket(4, '', None)
        self.assertEqual(self.run_desk('history').splitlines(), [
            '2026-11-26 完成 T-0002 项目 标题 2',
            '2026-11-24 已放弃 T-0003 项目 标题 3',
        ])
        self.env['TZ'] = 'America/Los_Angeles'
        self.assertEqual(self.run_desk('history').splitlines(), [
            '2026-11-25 完成 T-0002 项目 标题 2',
            '2026-11-24 已放弃 T-0003 项目 标题 3',
        ])

    def test_order_uses_actual_time_with_offsets_and_fractional_seconds(self):
        self.ticket(1, '2026-11-26T00:30:00+08:00')
        self.ticket(2, '2026-11-25T17:00:00+00:00')
        self.ticket(3, '2026-11-25T17:00:00.500000+00:00')
        rows = json.loads(self.run_desk('history', '--json'))
        self.assertEqual([row['id'] for row in rows], ['T-0003', 'T-0002', 'T-0001'])

    def test_default_limit_custom_limit_and_all(self):
        self.many_tickets()
        lines = self.run_desk('history').splitlines()
        self.assertEqual(len(lines), 21)
        self.assertEqual([line.split()[2] for line in lines[:-1]],
                         [f'T-{number:04d}' for number in range(23, 3, -1)])
        self.assertEqual(lines[-1], '还有 3 件更早的，用 --limit 或 --all 查看')
        lines = self.run_desk('history', '--limit', '1').splitlines()
        self.assertEqual(lines, ['2026-11-23 完成 T-0023 项目 标题 23',
                                 '还有 22 件更早的，用 --limit 或 --all 查看'])
        lines = self.run_desk('history', '--limit', '23').splitlines()
        self.assertEqual(len(lines), 23)
        self.assertEqual(lines[-1], '2026-11-01 完成 T-0001 项目 标题 1')
        self.assertEqual(self.run_desk('history', '--all').splitlines(), lines)
        self.assertEqual(self.run_desk('history', '--all', '--limit', '1').splitlines(), lines)

    def test_invalid_limit(self):
        for value in ('0', '-1', '1.5', '文字'):
            with self.subTest(limit=value):
                error = self.run_desk('history', '--limit', value, code=2)
                self.assertIn('--limit', error)
                self.assertIn(value, error)
        self.assertIn('期望整数 ≥ 1', self.run_desk('history', '--limit', '0', code=2))
        self.run_desk('history', '--all', '--limit', '0', code=2)

    def test_project_filter_before_limit_and_count(self):
        self.many_tickets()
        self.ticket(24, '2026-11-24T12:00:00+00:00', 'dropped', '其他')
        lines = self.run_desk('history', '--project', '项目', '--limit', '2').splitlines()
        self.assertEqual(lines, ['2026-11-23 完成 T-0023 项目 标题 23',
                                 '2026-11-22 完成 T-0022 项目 标题 22',
                                 '还有 21 件更早的，用 --limit 或 --all 查看'])
        self.assertEqual(self.run_desk('history', '--project', '其他'),
                         '2026-11-24 已放弃 T-0024 其他 标题 24')
        self.assertEqual(self.run_desk('history', '--project', '不存在'), '没有已结束的工单')

    def test_empty_history(self):
        self.assertEqual(self.run_desk('history'), '没有已结束的工单')
        self.assertEqual(self.run_desk('history', '--json'), '[]')
        self.assertFalse(Path(self.env['DESK_HOME']).exists())
        with mock.patch.dict(os.environ, self.env):
            with closing(connect()):
                pass
        self.assertEqual(self.run_desk('history'), '没有已结束的工单')
        self.ticket(1, None, None)
        self.assertEqual(self.run_desk('history', '--all'), '没有已结束的工单')
        self.assertEqual(self.run_desk('history', '--all', '--json'), '[]')

    def test_json_fields_limits_and_project(self):
        self.many_tickets()
        self.ticket(24, '2026-11-24T12:00:00+00:00', 'dropped', '其他')
        rows = json.loads(self.run_desk('history', '--json'))
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0], {'id': 'T-0024', 'project': '其他', 'title': '标题 24',
                                   'stage': 'dropped', 'ended_at': '2026-11-24T12:00:00+00:00'})
        rows = json.loads(self.run_desk('history', '--json', '--limit', '2',
                                       '--project', '项目'))
        self.assertEqual([row['id'] for row in rows], ['T-0023', 'T-0022'])
        self.assertTrue(all(row['stage'] == 'done' for row in rows))
        rows = json.loads(self.run_desk('history', '--json', '--all', '--limit', '1'))
        self.assertEqual(len(rows), 24)

    def test_list_all_help_mentions_history(self):
        self.assertIn('含已结束的；只看已结束的用 desk history', self.run_desk('list', '--help'))


if __name__ == '__main__':
    unittest.main()
