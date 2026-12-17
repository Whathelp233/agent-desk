import os
import tempfile
import unittest
from unittest.mock import patch

from desk.brief import brief, width
from desk.model import now_time, stamp
from desk.store import connect


class BriefTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.dict(os.environ, {
            'DESK_HOME': self.tmp.name, 'DESK_NOW': '2026-11-23T12:00:00+00:00', 'TZ': 'UTC',
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = connect()
        self.addCleanup(self.db.close)
        self.now = now_time()

    def ticket(self, number, project, state='ready', title='标题'):
        self.db.execute(
            'insert into tickets(id,title,project,dir,created_at,report_state,report_note,'
            'report_at) values(?,?,?,?,?,?,?,?)',
            (f'T-{number:04d}', title, project, self.tmp.name, stamp(self.now),
             state, '说明', stamp(self.now)),
        )

    def test_empty_and_focus_park_monday(self):
        self.assertEqual(brief(self.db, self.tmp.name, self.now), '')
        self.ticket(1, 'other')
        self.db.execute("insert into parks values('parked','2026-12-01T23:59:59+00:00')")
        self.db.execute("insert into kv values('focus','{\"project\":\"other\",\"until\":null}')")
        self.db.execute("delete from kv where key='last_brief_at'")
        result = brief(self.db, self.tmp.name, self.now)
        self.assertIn('other 等你的 1 件', result)
        self.assertIn('搁置中：parked', result)
        self.assertNotIn('搁置中', brief(self.db, self.tmp.name, self.now))
        self.db.execute("insert into parks values('other','2026-12-01T23:59:59+00:00')")
        self.assertEqual(brief(self.db, self.tmp.name, self.now), '')

    def test_summary_limit_and_width(self):
        for number in range(1, 9):
            self.ticket(number, 'main', title='长' * 100)
        self.ticket(10, 'other', 'blocked')
        self.db.execute("insert into kv values('focus','{\"project\":\"main\",\"until\":null}')")
        self.db.execute(
            "insert into jobs(ticket_id,started_at,ended_at) "
            "values('T-0001','2026-11-22T00:00:00+00:00','2026-11-23T11:00:00+00:00')"
        )
        result = brief(self.db, self.tmp.name, self.now)
        self.assertLessEqual(len(result.splitlines()), 8)
        self.assertIn('还有 4 件', result)
        self.assertIn('新结束 1 个（成功 0，失败 1）', result)
        self.assertTrue(all(width(line) <= 100 for line in result.splitlines()))
        self.assertIn('…', result)

    def test_other_projects_are_grouped(self):
        self.ticket(1, 'main')
        self.ticket(2, 'other', 'blocked')
        self.ticket(3, 'other')
        self.db.execute("insert into kv values('focus','{\"project\":\"main\",\"until\":null}')")
        result = brief(self.db, self.tmp.name, self.now)
        self.assertIn('other 2 件（1 验收 1 受阻）', result)

    def test_alerts_count_as_rows_in_header_summary_and_hidden(self):
        self.ticket(1, 'main')
        self.ticket(2, 'other')
        self.db.execute("insert into kv values('focus','{\"project\":\"main\",\"until\":null}')")
        state = {
            'unclaimed': [],
            'failed': [{'ticket': 'T-0001', 'title': '标题', 'exit_code': 3},
                       {'ticket': 'T-0002', 'title': '标题', 'exit_code': None}],
            'stalled': [{'ticket': 'T-0001', 'title': '标题', 'minutes': 31}],
            'idle': [{'ticket': 'T-0002', 'title': '标题', 'minutes': 31}],
        }
        with patch('desk.watch.snapshot', return_value=state):
            result = brief(self.db, self.tmp.name, self.now)
            self.assertIn('main 等你的 3 件', result)
            self.assertIn('✗ T-0001', result)
            self.assertIn('⚠ T-0001', result)
            self.assertIn('✓ T-0001', result)
            self.assertIn('other 3 件（1 验收 1 失败 1 没人做）', result)

            state['idle'].append({'ticket': 'T-0001', 'title': '标题', 'minutes': 31})
            for number in range(3, 6):
                self.ticket(number, 'main')
            result = brief(self.db, self.tmp.name, self.now)
            self.assertIn('main 等你的 7 件', result)
            self.assertIn('! T-0001', result)
            self.assertIn('还有 5 件', result)

    def test_priority_order_and_ask_age(self):
        self.ticket(1, 'main', 'blocked')
        self.ticket(2, 'main', 'ready')
        self.ticket(3, 'main', 'ready')
        self.db.execute(
            "insert into questions(ticket_id,text,rec,options_json,asked_at) "
            "values('T-0003','问题','推荐','[]','2026-11-20T12:00:00+00:00')"
        )
        self.db.execute("insert into kv values('focus','{\"project\":\"main\",\"until\":null}')")
        result = brief(self.db, self.tmp.name, self.now)
        self.assertLess(result.index('T-0003'), result.index('T-0002'))
        self.assertLess(result.index('T-0002'), result.index('T-0001'))
        self.assertIn('等 3 天', result)

    def test_answered_format_order_and_other_count(self):
        self.ticket(1, 'main', 'ready')
        self.ticket(2, 'main', 'ready')
        self.ticket(3, 'main', 'ready')
        self.ticket(4, 'other', 'ready')
        for number, answer_at in [(2, '2026-11-23T12:02:00+00:00'),
                                  (4, '2026-11-23T12:01:00+00:00')]:
            self.db.execute(
                'insert into questions(ticket_id,text,rec,options_json,asked_at,answered_at,answer) '
                'values(?,?,?,?,?,?,?)',
                (f'T-{number:04d}', '问题', '推荐', '[]', stamp(self.now), answer_at, '原话'))
        self.db.execute(
            "insert into questions(ticket_id,text,rec,options_json,asked_at) "
            "values('T-0003','问题','推荐','[]','2026-11-22T12:00:00+00:00')")
        self.db.execute("insert into kv values('focus','{\"project\":\"main\",\"until\":null}')")
        result = brief(self.db, self.tmp.name, self.now)
        self.assertIn('→ T-0002 标题：已答「原话」，待处理', result)
        self.assertLess(result.index('T-0003'), result.index('T-0002'))
        self.assertLess(result.index('T-0002'), result.index('T-0001'))
        self.assertIn('other 1 件（1 已答）', result)
