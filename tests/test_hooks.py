import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')


class HookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(
            os.environ, DESK_HOME=self.tmp.name + '/state',
            DESK_NOW='2026-11-25T12:00:00+00:00',
        )

        for key in ('DESK_STARTUP', 'DESK_WORKER'):
            self.env.pop(key, None)

    def call(self, *args, raw=''):
        process = subprocess.run(
            [sys.executable, BIN, *args], input=raw, env=self.env,
            text=True, capture_output=True,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return process.stdout.strip()

    @staticmethod
    def data(command, tool='Bash'):
        return json.dumps({'tool_name': tool, 'tool_input': {'command': command}})

    def test_pre_bash(self):
        self.call('hold', 'add', 'h', '--name', '设备', '--host', '192.0.2.10',
                  '--reason', '禁止')
        out = self.call('hook', 'pre-bash', raw=self.data('ssh 192.0.2.10'))
        self.assertEqual(json.loads(out)['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.call('hook', 'pre-bash', raw=self.data('ping 192.0.2.10')), '')
        self.assertEqual(
            self.call('hook', 'pre-bash', raw=self.data('ssh 192.0.2.10', 'Read')), ''
        )
        self.assertIn('保守拦截', self.call('hook', 'pre-bash', raw='ssh broken {'))
        self.assertEqual(self.call('hook', 'pre-bash', raw='not json'), '')
        self.env['DESK_HOME'] = self.tmp.name + '/file'
        Path(self.env['DESK_HOME']).write_text('x')
        self.assertIn('数据库不可用', self.call('hook', 'pre-bash', raw=self.data('ssh host')))
        self.assertEqual(self.call('hook', 'pre-bash', raw=self.data('echo ok')), '')

    def test_nested_commands_and_permitted_hold_add(self):
        self.call('hold', 'add', 'h', '--name', '设备', '--host', '192.0.2.10',
                  '--reason', '禁止')
        commands = [
            'timeout 10 bash -lc "ssh demo@192.0.2.10 \'ros2 topic list\'"',
            "bash -c 'desk hold lift no-car'",
        ]
        for command in commands:
            with self.subTest(command=command):
                result = json.loads(self.call('hook', 'pre-bash', raw=self.data(command)))
                self.assertEqual(result['hookSpecificOutput']['permissionDecision'], 'deny')
                if 'hold lift' in command:
                    self.assertEqual(
                        result['hookSpecificOutput']['permissionDecisionReason'],
                        '解除 hold 或直接修改 desk 数据库只能由用户本人在自己的终端做，'
                        'Claude 会话里不允许。',
                    )
        self.assertEqual(self.call(
            'hook', 'pre-bash', raw=self.data('desk hold add h --name x --host y --reason z')
        ), '')

    def test_session_start_output(self):
        raw = json.dumps({'cwd': self.tmp.name})
        self.assertEqual(self.call('hook', 'session-start', raw=raw), '')
        ident = self.call('add', '标题', '--project', Path(self.tmp.name).name)
        self.call('report', ident, 'ready')
        self.assertEqual(self.call('hook', 'session-start', raw=raw), '')
        self.assertIn('标题', self.call('brief', '--cwd', self.tmp.name))

    def test_project_notice_is_scoped_and_optional(self):
        import sqlite3
        from contextlib import closing
        root = Path(self.tmp.name)
        self.env['DESK_STARTUP'] = 'project'
        self.call('project', 'add', 'local', str(root / 'repo'))
        self.call('project', 'add', 'other', str(root / 'repo' / 'nested'))
        self.call('focus', 'other')
        for project in ('local', 'other', 'other'):
            ident = self.call('add', 'PRIVATE TITLE', '--project', project)
            self.call('ask', ident, 'PRIVATE TASK', '--rec', 'PRIVATE ANSWER')

        def start(cwd):
            return self.call('hook', 'session-start', raw=json.dumps({'cwd': str(cwd)}))

        self.assertEqual(json.loads(start(root / 'repo')), {'systemMessage': 'Desk · 当前项目有 1 项待处理'})
        self.assertEqual(json.loads(start(root / 'repo' / 'nested')), {'systemMessage': 'Desk · 当前项目有 2 项待处理'})
        self.assertEqual(start(root / 'local'), '')
        self.assertEqual(start(root / 'repo-other'), '')
        self.env['DESK_STARTUP'] = 'invalid'
        self.assertEqual(start(root / 'repo'), '')
        self.env['DESK_STARTUP'] = 'project'
        self.env['DESK_WORKER'] = '1'
        self.assertEqual(start(root / 'repo'), '')
        with closing(sqlite3.connect(root / 'state' / 'desk.db')) as db:
            self.assertIsNone(db.execute("SELECT value FROM kv WHERE key='last_brief_at'").fetchone())

    def test_worker_does_not_start_or_continue_but_keeps_guards(self):
        self.env['DESK_WORKER'] = '1'
        self.assertEqual(self.call('hook', 'session-start', raw='{}'), '')
        self.assertEqual(self.call('hook', 'stop', raw='{}'), '')
        self.assertFalse(Path(self.env['DESK_HOME']).exists())
        self.call('hold', 'add', 'h', '--name', '设备', '--host', '192.0.2.10', '--reason', '测试')
        out = self.call('hook', 'pre-bash', raw=self.data('ssh 192.0.2.10'))
        self.assertEqual(json.loads(out)['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_session_start_error_is_logged_without_output(self):
        self.assertEqual(self.call('hook', 'session-start', raw='{'), '')
        log = Path(self.env['DESK_HOME']) / 'hook-errors.log'
        self.assertTrue(log.read_text(encoding='utf-8').strip())
