from contextlib import closing
import json
import os
import select
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from desk.mcp import command_args

BIN = str(Path(__file__).resolve().parents[1] / 'bin' / 'desk')


class McpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, DESK_HOME=self.tmp.name + '/state',
                        DESK_NOW='2026-11-25T12:00:00+00:00', TMPDIR=self.tmp.name)
        self.proc = subprocess.Popen([sys.executable, BIN, 'mcp'], env=self.env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        self.addCleanup(self.stop)
        self.seq = 0
        self.buffer = b''

    def stop(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=5)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def send(self, value):
        self.proc.stdin.write((json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8'))
        self.proc.stdin.flush()

    def receive(self):
        while b'\n' not in self.buffer:
            self.assertTrue(select.select([self.proc.stdout], [], [], 5)[0], '服务没有响应')
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            self.assertTrue(chunk, '服务提前退出')
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b'\n', 1)
        return json.loads(line)

    def request(self, method, params=None):
        self.seq += 1
        self.send({'jsonrpc': '2.0', 'id': self.seq, 'method': method, 'params': params or {}})
        return self.receive()

    def initialize(self, elicitation=False):
        caps = {'elicitation': {}} if elicitation else {}
        return self.request('initialize', {'protocolVersion': '2025-06-18',
                                           'capabilities': caps})

    def call(self, name, **args):
        return self.request('tools/call', {'name': name, 'arguments': args})['result']

    def text(self, output):
        self.assertFalse(output['isError'], output)
        return output['content'][0]['text']

    def add(self, title='标题', project='项目'):
        return self.text(self.call('desk_add', title=title, project=project, dir=self.tmp.name))

    def ask(self, ident):
        self.text(self.call('desk_ask', id=ident, question='怎么做？', recommendation='是',
                            options=['否']))

    def db(self, sql, args=()):
        with closing(sqlite3.connect(self.env['DESK_HOME'] + '/desk.db')) as db, db:
            return db.execute(sql, args).fetchall()

    def test_protocol_and_tools(self):
        self.assertEqual(self.initialize()['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(self.request('initialize', {'protocolVersion': '未知'})['result']
                         ['protocolVersion'], '2025-06-18')
        self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        self.assertEqual(self.request('ping')['result'], {})
        tools = self.request('tools/list')['result']['tools']
        names = {tool['name'] for tool in tools}
        self.assertEqual(names, {'desk_brief', 'desk_list', 'desk_history', 'desk_show',
                                 'desk_review',
                                 'desk_answer', 'desk_add', 'desk_ask', 'desk_report',
                                 'desk_log', 'desk_done', 'desk_drop', 'desk_claim',
                                 'desk_release', 'desk_handoff'})
        self.assertTrue(all('hold' not in name for name in names))
        self.assertTrue(all('required' in tool['inputSchema'] for tool in tools))
        history = next(tool for tool in tools if tool['name'] == 'desk_history')
        self.assertEqual(history['description'], '查看已完成或已放弃的工单时使用')
        self.assertEqual(history['annotations'], {'readOnlyHint': True})
        self.assertEqual(history['inputSchema'], {
            'type': 'object', 'properties': {'project': {'type': 'string'},
                                           'limit': {'type': 'integer', 'minimum': 1}},
            'required': [],
        })
        self.assertTrue(self.call('desk_show', id='missing')['isError'])
        self.assertTrue(self.call('desk_show')['isError'])
        self.assertTrue(self.call('desk_show', id=3)['isError'])
        self.assertTrue(self.call('unknown')['isError'])
        self.assertEqual(self.request('unknown')['error']['code'], -32601)
        self.proc.stdin.write('{坏 JSON\n'.encode('utf-8'))
        self.proc.stdin.flush()
        bad = self.receive()
        self.assertIsNone(bad['id'])
        self.assertEqual(bad['error']['code'], -32700)

    def test_all_tool_calls(self):
        self.initialize()
        self.assertEqual(self.text(self.call('desk_brief')), '没有等用户的事')
        self.assertEqual(self.text(self.call('desk_review')), '没有等你回答的问题')
        ident = self.add()
        self.assertIn(ident, self.text(self.call('desk_list', project='项目', all=True)))
        self.assertIn('标题', self.text(self.call('desk_show', id=ident)))
        self.ask(ident)
        review = self.text(self.call('desk_review', project='项目'))
        self.assertIn('怎么做？', review)
        self.assertIn('是', review)
        self.assertIn('否', review)
        self.assertIn('请用你的提问工具', review)
        self.assertEqual(self.text(self.call('desk_review', project='其他')), '没有等你回答的问题')
        self.text(self.call('desk_answer', id=ident, user_words='用户原话'))
        self.text(self.call('desk_report', id=ident, state='progress', note='进行中'))
        self.text(self.call('desk_claim', id=ident, session='会话'))
        self.text(self.call('desk_release', id=ident))
        self.text(self.call('desk_log', id=ident, text='记录'))
        self.text(self.call('desk_done', id=ident, note='完成'))
        other = self.add('废弃')
        self.text(self.call('desk_drop', id=other, reason='不再需要'))
        self.assertEqual(self.db('select answer from questions'), [('用户原话',)])

    def test_handoff(self):
        self.initialize(False)
        ident = self.add()
        self.text(self.call('desk_claim', id=ident, session='first'))
        self.text(self.call('desk_handoff', id=ident, note='复查工作树'))
        self.assertTrue(self.call('desk_done', id=ident, note='完成')['isError'])
        self.text(self.call('desk_claim', id=ident, session='second'))
        self.assertIn('复查工作树', self.text(self.call('desk_show', id=ident)))
        self.text(self.call('desk_done', id=ident, note='完成'))

    def test_history_arguments_and_calls(self):
        self.assertEqual(command_args('desk_history', {}), ['history'])
        self.assertEqual(command_args('desk_history', {'project': '项目', 'limit': 2}),
                         ['history', '--project', '项目', '--limit', '2'])
        self.initialize()
        self.assertEqual(self.text(self.call('desk_history')), '没有已结束的工单')
        ident = self.add('完成', '甲')
        self.text(self.call('desk_done', id=ident, note='完成'))
        other = self.add('放弃', '乙')
        self.text(self.call('desk_drop', id=other, reason='不再需要'))
        with closing(sqlite3.connect(self.env['DESK_HOME'] + '/desk.db')) as db, db:
            db.execute('update tickets set ended_at=? where id=?',
                       ('2026-11-26T12:00:00+00:00', other))
        self.add('未结束', '甲')
        lines = self.text(self.call('desk_history')).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn(f'已放弃 {other} 乙 放弃', lines[0])
        self.assertIn(f'完成 {ident} 甲 完成', lines[1])
        lines = self.text(self.call('desk_history', limit=1)).splitlines()
        self.assertIn(other, lines[0])
        self.assertEqual(lines[-1], '还有 1 件更早的，用 --limit 或 --all 查看')
        lines = self.text(self.call('desk_history', project='甲', limit=1)).splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(ident, lines[0])
        for value in (0, -1, '2', 1.5, True):
            with self.subTest(limit=value):
                self.assertTrue(self.call('desk_history', limit=value)['isError'])
        self.assertTrue(self.call('desk_history', project=3)['isError'])
        self.assertEqual(self.request('ping')['result'], {})

    def elicitation_request(self, ident):
        self.ask(ident)
        self.seq += 1
        request_id = self.seq
        self.send({'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call',
                   'params': {'name': 'desk_review', 'arguments': {}}})
        request = self.receive()
        self.assertEqual(request['method'], 'elicitation/create')
        enum = request['params']['requestedSchema']['properties']['answer']['enum']
        self.assertIn('是', enum)
        self.assertIn('先跳过', enum)
        return request_id, request['id']

    def test_elicitation_accept_and_queue(self):
        self.initialize(True)
        ident = self.add()
        self.text(self.call('desk_claim', id=ident, session='owner'))
        request_id, elicit_id = self.elicitation_request(ident)
        self.send({'jsonrpc': '2.0', 'id': 999, 'method': 'ping'})
        self.send({'jsonrpc': '2.0', 'id': elicit_id, 'result': {
            'action': 'accept', 'content': {'answer': '是', 'note': '补充内容'}}})
        response = self.receive()
        self.assertEqual(response['id'], request_id)
        self.assertIn('是；补充：补充内容', self.text(response['result']))
        self.assertEqual(self.receive(), {'jsonrpc': '2.0', 'id': 999, 'result': {}})
        self.assertEqual(self.db('select answer from questions'), [('是；补充：补充内容',)])
        self.assertEqual(self.db("select actor from events where kind='answer'"), [('owner',)])
        self.assertEqual(self.db("select text from events where kind='log'"),
                         [('通过会话表单回答',)])

    def test_elicitation_skip_decline_and_other(self):
        self.initialize(True)
        ident = self.add()
        for response in ({'action': 'accept', 'content': {'answer': '先跳过'}},
                         {'action': 'decline'}, {'action': 'cancel'}):
            request_id, elicit_id = self.elicitation_request(ident)
            self.send({'jsonrpc': '2.0', 'id': elicit_id, 'result': response})
            reply = self.receive()
            self.assertEqual(reply['id'], request_id)
            expected = '用户跳过了' if response['action'] == 'accept' else '用户没有回答'
            self.assertIn(expected, self.text(reply['result']))
            self.assertEqual(self.db('select answer from questions order by id desc limit 1'),
                             [(None,)])
        request_id, elicit_id = self.elicitation_request(ident)
        self.send({'jsonrpc': '2.0', 'id': elicit_id, 'result': {
            'action': 'accept', 'content': {'answer': '其他（写在补充里）', 'note': '自填'}}})
        self.assertEqual(self.receive()['id'], request_id)
        self.assertEqual(self.db('select answer from questions order by id desc limit 1'),
                         [('自填',)])

    def test_review_oldest_open_question(self):
        self.initialize()
        first = self.add('最早', '甲')
        second = self.add('较晚', '甲')
        self.ask(first)
        self.ask(second)
        self.assertIn(first, self.text(self.call('desk_review', project='甲')))
        self.text(self.call('desk_done', id=first, note='结束'))
        self.assertIn(second, self.text(self.call('desk_review', project='甲')))


if __name__ == '__main__':
    unittest.main()
