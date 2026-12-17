import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from desk.activity import running_subagents, session_activity

ROOT = Path(__file__).resolve().parents[1]


class ActivityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ, DESK_HOME=self.tmp.name)

    def hook(self, data):
        result = subprocess.run([str(ROOT / 'bin/desk-activity')], input=data, text=True,
                                capture_output=True, env=self.env)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_hooks_and_invalid_input(self):
        self.hook(json.dumps({'cwd': '/tmp/project', 'session_id': 's',
                              'hook_event_name': 'PreToolUse'}))
        directory = self.root / 'activity/s'
        self.assertTrue((directory / 'main').exists())
        self.assertEqual((directory / 'cwd').read_text(), '/tmp/project\n')
        agent = directory / 'agent-a1'
        payload = {'agent_type': 'general-purpose', 'agent_id': 'a1',
                   'hook_event_name': 'PreToolUse', 'session_id': 's'}
        self.hook(json.dumps(payload))
        self.assertEqual(agent.read_text(), 'general-purpose\n')
        os.utime(agent, (1, 1))
        self.hook(json.dumps(payload))
        self.assertGreater(agent.stat().st_mtime, 1)
        payload['hook_event_name'] = 'SubagentStop'
        self.hook(json.dumps(payload))
        self.assertFalse(agent.exists())
        self.assertTrue((directory / 'done/agent-a1').exists())
        for value in ('', '乱码', '{', json.dumps({'session_id': '../bad',
                      'hook_event_name': 'PreToolUse'}),
                      json.dumps({'session_id': 's', 'agent_id': '../bad',
                                  'hook_event_name': 'PreToolUse'})):
            self.hook(value)
        self.assertEqual(sorted(p.name for p in directory.iterdir()), ['cwd', 'done', 'main'])

    def test_readers(self):
        directory = self.root / 'activity/s'
        directory.mkdir(parents=True)
        (directory / 'done').mkdir()
        now = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)
        for name, age in [('main', 10), ('agent-new', 60), ('agent-old', 21601),
                          ('done/agent-done', 10)]:
            path = directory / name
            path.write_text('类型\n')
            os.utime(path, (now.timestamp() - age, now.timestamp() - age))
        with mock.patch.dict(os.environ, {'DESK_HOME': self.tmp.name}):
            self.assertEqual(session_activity('s').timestamp(), now.timestamp() - 10)
            self.assertIsNone(session_activity('../bad'))
            self.assertEqual(running_subagents(now), [
                {'session': 's', 'agent_id': 'new', 'agent_type': '类型', 'idle_minutes': 1}])
