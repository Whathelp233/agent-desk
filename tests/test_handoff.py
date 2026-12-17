"""两个独立进程共用临时 Desk，验收使用 test_workflow 的隔离运行器。"""
import json
import subprocess
import unittest

import test_workflow as flow


class HandoffTest(unittest.TestCase):
    setUp = flow.WorkflowTest.setUp
    desk = flow.WorkflowTest.desk

    def clients(self):
        for key in ('DESK_SESSION_ID', 'CLAUDE_SESSION_ID', 'CLAUDE_CODE_SESSION_ID',
                    'CODEX_SESSION_ID', 'CODEX_THREAD_ID', 'CLAUDE_ENV_FILE'):
            self.env.pop(key, None)
        self.codex = dict(self.env, CODEX_SESSION_ID='codex-a')
        self.claude = dict(self.env, CLAUDE_CODE_SESSION_ID='claude-b')

    def test_no_claude_default_and_codex_thread_fallback(self):
        self.clients()
        self.env['CLAUDECODE'] = '1'
        self.desk('claim', self.parent, code=3)
        del self.env['CLAUDECODE']
        self.env['CODEX_THREAD_ID'] = 'thread-one'
        self.desk('claim', self.parent)
        self.env['CODEX_THREAD_ID'] = 'thread-two'
        self.desk('claim', self.parent, code=3)

    def test_concurrent_claim(self):
        self.clients()
        procs = [subprocess.Popen([flow.BIN, 'claim', self.parent], env=env, cwd=self.root,
                                  stderr=subprocess.DEVNULL) for env in (self.codex, self.claude)]
        codes = [p.wait(timeout=5) for p in procs]
        self.assertEqual(sorted(codes), [0, 3])
        self.env = (self.codex, self.claude)[codes.index(3)]
        self.desk('accept', self.parent, '--test', 'ok', code=3)
        self.assertNotIn('pass', self.desk('checks', self.parent))

    def test_cross_client(self):
        self.clients()
        t = self.parent
        self.env = self.codex
        self.desk('claim', t)
        self.desk('accept', t, '--name', 'unit', '--test', 'ok')
        self.desk('handoff', t, '--note', ' ', code=2)
        self.env = self.claude
        for args in [('claim',), ('handoff', '--note', '干扰'), ('release',),
                     ('report', 'ready'), ('done',), ('drop', '--reason', '干扰'),
                     ('run', '--', 'true'), ('log', '干扰'), ('ask','问题','--rec','推荐')]:
            self.assertIn('会话', self.desk(args[0], t, *args[1:], code=3))
        self.env = self.codex
        self.desk('handoff', t, '--note', '已验收，待复查')
        self.desk('done', t, code=3)
        self.env = self.claude
        self.desk('run', t, '--', 'true', code=3)
        self.desk('claim', t)
        for i in range(11):
            self.desk('log', t, str(i))
        self.assertIn('已验收，待复查', self.desk('show', t))
        self.assertIn('pass', self.desk('checks', t))
        self.env = self.codex
        self.desk('done', t, code=3)
        self.env = self.claude
        self.desk('done', t)

    def test_start_resume_and_untrusted_input(self):
        self.clients()
        path = self.root / 'session.env'
        def start(sid, source):
            subprocess.run([flow.BIN, 'hook', 'session-start'], cwd=self.root, check=True,
                           env=dict(self.env, CLAUDE_ENV_FILE=str(path)), text=True,
                           input=json.dumps(dict(session_id=sid, source=source, cwd=str(self.root))))
        start('bad\nexit 1', 'startup')
        self.assertFalse(path.exists())
        for source in ('startup', 'resume'):
            start('claude-b', source)
            self.assertEqual(path.read_text().strip(), 'export DESK_SESSION_ID=claude-b')
            path.unlink()
        start('claude-b', 'resume')
        subprocess.run(['bash','-c','source "$1" && "$2" claim "$3"', 'bash', str(path),
                        flow.BIN,self.parent], cwd=self.root, env=self.env, check=True)
        self.env = self.codex
        self.desk('claim', self.parent, code=3)
        self.env = self.claude
        self.desk('handoff', self.parent, '--note', '已恢复')

    def test_expiry_takeover(self):
        self.clients()
        self.env = dict(self.codex, DESK_NOW='2026-12-17T01:00:00+00:00')
        self.desk('claim', self.parent, '--ttl', '1m')
        self.env = dict(self.claude, DESK_NOW='2026-12-17T01:02:00+00:00')
        self.desk('claim', self.parent)
        self.env = self.codex
        self.desk('release', self.parent, code=3)
