"""通过标准输入输出提供 desk MCP 工具。"""
import json
import os
import select
import sqlite3
import subprocess
import sys
import time
from collections import deque
from contextlib import closing
from pathlib import Path

from .guidance import LEVELS, RISKS
from .store import home, session_id

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'desk'
VERSIONS = {'2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'}
OTHER = '其他（写在补充里）'
SKIP = '先跳过'


def field(kind='string', **extra):
    return {'type': kind, **extra}


STRING = field()
TOOLS = {
    'desk_brief': ('查看当前项目等用户处理的事项时使用', {'cwd': STRING}, []),
    'desk_list': ('列出工单或查看指定项目工单时使用',
                  {'project': STRING, 'all': field('boolean')}, []),
    'desk_history': ('查看已完成或已放弃的工单时使用',
                     {'project': STRING, 'limit': field('integer', minimum=1)}, []),
    'desk_show': ('查看工单详情时使用', {'id': STRING}, ['id']),
    'desk_review': ('逐个向用户提出待回答的问题时使用', {'project': STRING}, []),
    'desk_answer': ('记录用户回答时使用；只填用户在对话里的原话，不得代答或改写',
                    {'id': STRING, 'user_words': STRING}, ['id', 'user_words']),
    'desk_add': ('需要新建工单跟踪事项时使用',
                 {'title': STRING, 'project': STRING, 'dir': STRING, 'parent': STRING,
                  'level': field(enum=list(LEVELS)), 'risk': field('array', items=field(enum=list(RISKS))),
                  'needs': field('array', items=STRING), 'check': field('array', items=STRING)}, ['title']),
    'desk_ask': ('需要用户决定工单问题时使用',
                 {'id': STRING, 'question': STRING, 'recommendation': STRING,
                  'options': field('array', items=STRING)},
                 ['id', 'question', 'recommendation']),
    'desk_report': ('汇报工单当前状态时使用',
                    {'id': STRING, 'state': field(enum=['ready', 'blocked', 'waiting',
                                                        'progress']), 'note': STRING},
                    ['id', 'state', 'note']),
    'desk_log': ('为工单记录进展时使用', {'id': STRING, 'text': STRING}, ['id', 'text']),
    'desk_done': ('工单完成时使用', {'id': STRING, 'note': STRING}, ['id', 'note']),
    'desk_drop': ('放弃工单时使用并记录原因', {'id': STRING, 'reason': STRING},
                  ['id', 'reason']),
    'desk_claim': ('认领工单时使用', {'id': STRING, 'session': STRING}, ['id']),
    'desk_handoff': ('交接已认领的工单', {'id': STRING, 'note': STRING}, ['id', 'note']),
    'desk_release': ('释放工单认领时使用', {'id': STRING}, ['id']),
}


def tool_list():
    return [{'name': name, 'description': desc,
             'inputSchema': {'type': 'object', 'properties': props, 'required': required},
             **({'annotations': {'readOnlyHint': True}} if name == 'desk_history' else {})}
            for name, (desc, props, required) in TOOLS.items()]


def result(text, error=False):
    return {'content': [{'type': 'text', 'text': text}], 'isError': error}


def command(args, env=None):
    proc = subprocess.run([sys.executable, str(BIN), *args], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding='utf-8')
    return result(proc.stdout.strip(), proc.returncode != 0)


def arguments_valid(name, args):
    if not isinstance(args, dict):
        return False
    _, props, required = TOOLS[name]
    if any(key not in args for key in required) or any(key not in props for key in args):
        return False
    for key, value in args.items():
        spec = props[key]
        kind = spec['type']
        if kind == 'string' and not isinstance(value, str):
            return False
        if kind == 'boolean' and not isinstance(value, bool):
            return False
        if kind == 'integer' and type(value) is not int:
            return False
        if kind == 'array' and (not isinstance(value, list)
                                or any(not isinstance(item, str) for item in value)):
            return False
        if kind == 'array' and 'enum' in spec['items']:
            if any(item not in spec['items']['enum'] for item in value):
                return False
        if 'enum' in spec and value not in spec['enum']:
            return False
    return True


def command_args(name, args):
    action = name.removeprefix('desk_')
    positional = {
        'add': ['title'], 'show': ['id'], 'answer': ['id', 'user_words'],
        'ask': ['id', 'question'], 'report': ['id', 'state'], 'log': ['id', 'text'],
        'done': ['id'], 'drop': ['id'], 'claim': ['id'], 'release': ['id'], 'handoff': ['id'],
    }
    flags = {
        'brief': [('cwd', '--cwd')], 'list': [('project', '--project')],
        'history': [('project', '--project'), ('limit', '--limit')],
        'add': [('project', '--project'), ('dir', '--dir'), ('parent', '--parent'), ('level', '--level')],
        'ask': [('recommendation', '--rec')], 'report': [('note', '--note')],
        'handoff': [('note', '--note')], 'done': [('note', '--note')], 'drop': [('reason', '--reason')],
        'claim': [('session', '--session')],
    }
    values = [action, *(args[key] for key in positional.get(action, []))]
    for key, flag in flags.get(action, []):
        if key in args:
            values.extend([flag, str(args[key])])
    if action == 'brief' and 'cwd' not in args:
        values.extend(['--cwd', os.getcwd()])
    if action == 'list' and args.get('all'):
        values.append('--all')
    if action == 'add':
        for key in ('needs', 'check', 'risk'):
            for value in args.get(key, []):
                values.extend(['--' + key, value])
    if action == 'ask':
        for option in args.get('options', []):
            values.extend(['--opt', option])
    return values


def next_question(project):
    path = home() / 'desk.db'
    if not path.exists():
        return None
    uri = path.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            'SELECT t.id, t.title, q.text, q.rec, q.options_json '
            'FROM tickets t JOIN questions q ON q.ticket_id=t.id '
            'WHERE t.ended_at IS NULL AND q.answered_at IS NULL '
            'AND (? IS NULL OR t.project=?) ORDER BY q.asked_at, q.id LIMIT 1',
            (project, project),
        ).fetchone()


class Server:
    def __init__(self):
        import uuid
        self.session = session_id()
        if self.session == 'default':
            self.session = 'mcp-' + uuid.uuid4().hex
        self.claims = {}
        self.elicitation = False
        self.sequence = 0
        self.pending = deque()
        self.buffer = b''

    def send(self, message):
        print(json.dumps(message, ensure_ascii=False), flush=True)

    def read(self, timeout=None):
        deadline = time.monotonic() + timeout if timeout is not None else None
        while b'\n' not in self.buffer:
            wait = max(0, deadline - time.monotonic()) if deadline is not None else None
            if not select.select([sys.stdin.buffer], [], [], wait)[0]:
                return None
            data = os.read(sys.stdin.fileno(), 65536)
            if not data:
                if not self.buffer:
                    raise EOFError
                self.buffer += b'\n'
                break
            self.buffer += data
        line, self.buffer = self.buffer.split(b'\n', 1)
        try:
            return json.loads(line)
        except (ValueError, UnicodeDecodeError):
            self.send({'jsonrpc': '2.0', 'id': None,
                       'error': {'code': -32700, 'message': 'JSON 解析失败'}})
            return False

    def elicit(self, question):
        options = list(dict.fromkeys([question['rec'], *json.loads(question['options_json']),
                                      OTHER, SKIP]))
        schema = {'type': 'object', 'properties': {
            'answer': field(title='你的选择', enum=options),
            'note': field(title='补充（可空）')}, 'required': ['answer']}
        self.sequence += 1
        ident = f'desk-{self.sequence}'
        self.send({'jsonrpc': '2.0', 'id': ident, 'method': 'elicitation/create',
                   'params': {'message': f"{question['title']}\n\n{question['text']}\n\n"
                                         f"推荐：{question['rec']}",
                              'requestedSchema': schema}})
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                message = self.read(deadline - time.monotonic())
            except EOFError:
                return None
            if message is None:
                return None
            if isinstance(message, dict) and message.get('id') == ident and 'method' not in message:
                return message.get('result')
            if message is not False:
                self.pending.append(message)
        return None

    def review(self, args):
        question = next_question(args.get('project'))
        if question is None:
            return result('没有等你回答的问题')
        options = json.loads(question['options_json'])
        if not self.elicitation:
            return result(f"{question['title']}\n\n{question['text']}\n\n"
                          f"推荐：{question['rec']}\n选项：{'、'.join(options)}\n"
                          '请用你的提问工具（一次一个问题）问用户，拿到用户原话后调用 '
                          f"desk_answer。工单号：{question['id']}")
        response = self.elicit(question)
        if not isinstance(response, dict) or response.get('action') != 'accept':
            return result('用户没有回答')
        content = response.get('content')
        if not isinstance(content, dict) or not isinstance(content.get('answer'), str):
            return result('用户没有回答')
        answer = content['answer']
        note = content.get('note', '')
        if not isinstance(note, str):
            return result('用户没有回答')
        if answer == SKIP:
            return result(f"用户跳过了 {question['id']}")
        if answer == OTHER:
            answer = note
        elif note:
            answer += f'；补充：{note}'
        actor = self.claims.get(question['id'], self.session)
        saved = command(['answer', '--via-form', question['id'], '--', answer],
                        dict(os.environ, DESK_SESSION_ID=actor))
        if saved['isError']:
            return saved
        return result(f"用户对 {question['id']}「{question['title']}」的回答：{answer}。"
                      '请按这个回答继续处理该事项。')

    def call(self, params):
        if not isinstance(params, dict):
            return result('工具参数无效', True)
        name = params.get('name')
        if not isinstance(name, str) or name not in TOOLS:
            return result('未知工具', True)
        args = params.get('arguments', {})
        if not arguments_valid(name, args):
            return result('工具参数缺失或类型错误', True)
        if name == 'desk_review':
            return self.review(args)
        ticket = args.get('id')
        actor = self.claims.get(ticket, self.session)
        if name == 'desk_claim':
            actor = args.get('session', self.session)
        output = command(command_args(name, args), dict(os.environ, DESK_SESSION_ID=actor))
        if not output['isError']:
            if name == 'desk_claim':
                self.claims[ticket] = actor
            elif name in ('desk_handoff', 'desk_release', 'desk_done', 'desk_drop'):
                self.claims.pop(ticket, None)
        if name == 'desk_brief' and not output['isError'] and not output['content'][0]['text']:
            return result('没有等用户的事')
        return output

    def handle(self, message):
        if not isinstance(message, dict) or 'method' not in message:
            return
        if 'id' not in message:
            return
        ident = message['id']
        method = message['method']
        params = message.get('params', {})
        if method == 'initialize':
            params = params if isinstance(params, dict) else {}
            caps = params.get('capabilities', {})
            self.elicitation = isinstance(caps, dict) and 'elicitation' in caps
            version = params.get('protocolVersion')
            known = isinstance(version, str) and version in VERSIONS
            response = {'protocolVersion': version if known else '2025-06-18',
                        'capabilities': {'tools': {}},
                        'serverInfo': {'name': 'desk', 'version': '0.1.0'}}
        elif method == 'ping':
            response = {}
        elif method == 'tools/list':
            response = {'tools': tool_list()}
        elif method == 'tools/call':
            response = self.call(params)
        else:
            self.send({'jsonrpc': '2.0', 'id': ident,
                       'error': {'code': -32601, 'message': '未知方法'}})
            return
        self.send({'jsonrpc': '2.0', 'id': ident, 'result': response})

    def run(self):
        while True:
            try:
                message = self.pending.popleft() if self.pending else self.read()
            except EOFError:
                return
            if message is not False:
                self.handle(message)


def run():
    Server().run()
