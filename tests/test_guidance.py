import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from desk.guidance import recommend, failures
from desk.mcp import arguments_valid, command_args
from desk.store import SCHEMA

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'desk'


class GuidanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name

    def desk(self, *args, code=0, actor='a'):
        result = subprocess.run([BIN, *args], capture_output=True, text=True, cwd=self.home,
                                env=dict(os.environ, DESK_HOME=self.home, DESK_SESSION_ID=actor))
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        return result.stdout.strip()

    def test_level_and_risk(self):
        for level, model, effort in [('D1','luna','medium'), ('D2','luna','medium'),
                                     ('D3','sol','medium'), ('D4','astra','medium'),
                                     ('D5','astra','high')]:
            advice = recommend(level, [], 0)
            self.assertTrue(advice['model'].endswith(model))
            self.assertEqual(advice['reasoning_effort'], effort)
        self.assertEqual(recommend('D1', ['gpu-cost'], 0)['effective_level'], 'D4')
        self.assertEqual(recommend('D2', ['no-tests', 'multi-host'], 0)['effective_level'], 'D3')
        self.assertEqual(recommend('D5', ['core'], 0)['effective_level'], 'D5')

    def test_escalation(self):
        self.assertEqual([recommend('D2', [], n)['model'].split('-')[-1] for n in range(4)],
                         ['luna', 'sol', 'astra', 'astra'])
        self.assertTrue(recommend('D3', [], 1)['model'].endswith('astra'))
        self.assertIn('暂停', recommend('D5', [], 1)['review'])

    def test_separate_checks(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        for name, status, count in [('a','fail',1), ('b','fail',1), ('a','partial',1),
                                    ('a','error',1), ('a','fail',2), ('a','pass',1), ('b','pass',0)]:
            db.execute("INSERT INTO acceptance_runs(ticket_id,name,status,submitted_at,ended_at,locks,report) "
                       "VALUES('T',?,?,'now','now','[]','')", (name, status))
            self.assertEqual(failures(db, 'T'), count)

    def test_plan_show_and_ownership(self):
        parent = self.desk('add', 'main')
        child = self.desk('add', 'job', '--parent', parent, '--level', 'd2',
                          '--risk', 'core', '--risk', 'core')
        plan = json.loads(self.desk('plan', parent, '--json'))
        self.assertNotIn('guidance', plan[0])
        self.assertEqual(plan[1]['guidance']['risks'], ['core'])
        self.assertIn('D2 → D4', self.desk('show', child))
        self.assertIn('gpt-6.3-astra', self.desk('plan', parent))
        self.desk('claim', child)
        self.desk('model', child, '--clear', actor='b', code=3)
        self.assertIn('D4', self.desk('model', child, actor='b'))
        self.assertIn('gpt-6.2-sol', self.desk('model', child, '--level', 'D3'))
        self.assertEqual(self.desk('model', child, '--clear', '--json'), 'null')
        self.desk('done', child)
        self.desk('model', child, '--level', 'D1', code=3)

    def test_invalid_and_mcp(self):
        self.desk('add', 'invalid', '--risk', 'core', code=2)
        args = dict(title='job', level='D1', risk=['core'])
        self.assertTrue(arguments_valid('desk_add', args))
        self.assertFalse(arguments_valid('desk_add', dict(args, risk=['bad'])))
        ident = self.desk(*command_args('desk_add', args))
        self.assertEqual(ident, 'T-0001')
        self.desk('model', ident, '--level', 'D1', '--clear', code=2)
        self.assertEqual(json.loads(self.desk('model', ident, '--json'))['effective_level'], 'D4')
