"""Claude hook 标准输入输出。"""
from contextlib import closing
import json
import os
import re
import sys
from pathlib import Path
from .holds import check_command, is_ssh
from .model import now_time
from .store import connect, home


def deny(reason: str) -> None:
    output = {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                    'permissionDecision': 'deny',
                                    'permissionDecisionReason': reason}}
    print(json.dumps(output, ensure_ascii=False))


def pre_bash(raw: str) -> None:
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('输入不是对象')
    except (ValueError, TypeError):
        if is_ssh(raw):
            deny('desk 无法解析 hook 输入，保守拦截 ssh 类命令')
        return
    if data.get('tool_name') != 'Bash':
        return
    tool_input = data.get('tool_input')
    command = tool_input.get('command', '') if isinstance(tool_input, dict) else ''
    if not isinstance(command, str):
        command = ''
    try:
        match = check_command(command, [], now_time())
        if match and match.id == 'self-protect':
            deny('解除 hold 或直接修改 desk 数据库只能由用户本人在自己的终端做，'
                 'Claude 会话里不允许。')
            return
        with closing(connect()) as db, db:
            match = check_command(command, db.execute('SELECT * FROM holds').fetchall(), now_time())
        if match:
            deny(
                f'hold「{match.name}」({match.id}) 拦截：命令连接 {match.host}。'
                f'原因：{match.reason}。只有用户本人能解除（在自己的终端运行 '
                f'desk hold lift {match.id} --for 2h）。请把相关工单记为 blocked'
                '（desk report <工单> blocked --note ...），继续不需要这台设备的部分。'
            )
    except Exception as exc:
        if is_ssh(command):
            deny(f'desk 数据库不可用，保守拦截 ssh 类命令：{exc}')


def session_start(raw: str) -> None:
    try:
        if os.environ.get('DESK_WORKER'):
            return
        data = json.loads(raw)
        env_file = os.environ.get('CLAUDE_ENV_FILE')
        sid = data.get('session_id')
        if env_file and isinstance(sid, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', sid):
            with open(env_file, 'a', encoding='utf-8') as stream:
                stream.write(f'\nexport DESK_SESSION_ID={sid}\n')
        # 启动时不知道用户意图，不消费手动简报的游标。
        if os.environ.get('DESK_STARTUP') != 'project' or not data.get('cwd'):
            return
        from .brief import project_notice
        if not (home() / 'desk.db').is_file():
            return
        with closing(connect()) as db:
            notice = project_notice(db, data['cwd'], now_time())
        if notice:
            print(json.dumps({'systemMessage': notice}, ensure_ascii=False))
    except Exception as exc:
        try:
            home().mkdir(parents=True, exist_ok=True)
            with (home() / 'hook-errors.log').open('a', encoding='utf-8') as log:
                log.write(f'{exc}\n')
        except OSError:
            pass


def post_write(raw: str) -> None:
    try:
        from .memlint import lint_file
        data = json.loads(raw)
        if data['tool_name'] not in ('Write', 'Edit', 'MultiEdit'):
            return
        path = Path(data['tool_input']['file_path']).expanduser()
        parts = path.parts
        if not any(parts[i:i + 2] == ('.claude', 'projects')
                   and len(parts) == i + 5 and parts[i + 3] == 'memory'
                   for i in range(len(parts))) or path.suffix != '.md':
            return
        issues = lint_file(path, path.read_text(encoding='utf-8'))
        if issues:
            reason = ('memory 写入检查：' + '；'.join(issues)
                      + '。memory 只留偏好、环境事实、坑和指针；进度、待办、提交号写 desk'
                      '（desk log/ask），项目历史写仓库 docs。请改写这条 memory。')
            print(json.dumps({'decision': 'block', 'reason': reason}, ensure_ascii=False))
    except Exception as exc:
        try:
            home().mkdir(parents=True, exist_ok=True)
            with (home() / 'hook-errors.log').open('a', encoding='utf-8') as log:
                log.write(f'{exc}\n')
        except OSError:
            pass


def stop_hook(raw: str) -> None:
    if os.environ.get('DESK_WORKER'):
        return
    try:
        from .autopilot import stop
        data = json.loads(raw)
        with closing(connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            result = stop(db, data, now_time())
        if result:
            print(json.dumps(result, ensure_ascii=False))
    except Exception as exc:
        print(f'desk stop hook：{exc}', file=sys.stderr)


def run(kind: str) -> None:
    raw = sys.stdin.read()
    if kind == 'stop':
        stop_hook(raw)
    elif kind == 'pre-bash':
        pre_bash(raw)
    elif kind == 'post-write':
        post_write(raw)
    else:
        session_start(raw)
