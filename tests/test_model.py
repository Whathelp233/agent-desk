import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

from desk.model import duration, end_date, resolve_project, stage

NOW = datetime(2026, 11, 25, tzinfo=timezone.utc)


class ModelTest(unittest.TestCase):
    def test_stages_and_priority(self):
        ticket = dict(ended_at=None, end_kind=None, report_state=None,
                      claim_until=None, after_id=None)
        self.assertEqual(stage(ticket, None, 0, True, NOW), 'idle')
        ticket['after_id'] = 'T-0001'
        self.assertEqual(stage(ticket, None, 0, False, NOW), 'waiting')
        self.assertEqual(stage(ticket, None, 0, True, NOW), 'idle')
        self.assertEqual(stage(ticket, None, 1, False, NOW), 'running')
        ticket['report_state'] = 'blocked'
        self.assertEqual(stage(ticket, None, 1, False, NOW), 'blocked')
        ticket['report_state'] = 'ready'
        self.assertEqual(stage(ticket, {'text': 'a'}, 1, False, NOW), 'ask')
        self.assertEqual(stage(ticket, None, 1, False, NOW), 'review')
        ticket['ended_at'], ticket['end_kind'] = 'x', 'dropped'
        self.assertEqual(stage(ticket, {'text': 'a'}, 1, False, NOW), 'dropped')
        ticket.update(ended_at=None, report_state='progress', after_id=None)
        self.assertEqual(stage(ticket, None, 0, True, NOW), 'idle')
        self.assertEqual(stage(ticket, None, 1, True, NOW), 'running')

    def test_project_prefixes_and_git_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(root + '/a/b')
            os.makedirs(root + '/a/bc')
            projects = [
                {'name': 'a', 'prefixes_json': json.dumps([root + '/a'])},
                {'name': 'b', 'prefixes_json': json.dumps([root + '/a/b'])},
            ]
            self.assertEqual(resolve_project(root + '/a/b', projects), 'b')
            self.assertEqual(resolve_project(root + '/a/bc', projects), 'a')
            subprocess.run(['git', 'init', '-q', root + '/a/b'], check=True)
            self.assertEqual(resolve_project(root + '/a/b', []), 'b')
            self.assertEqual(resolve_project(root + '/a/bc', []), 'bc')

    def test_duration_and_short_date(self):
        self.assertEqual(duration('2h').total_seconds(), 7200)
        with self.assertRaises(ValueError):
            duration('0h')
        self.assertGreater(end_date('01-01', NOW), NOW)
