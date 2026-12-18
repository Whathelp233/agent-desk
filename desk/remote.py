"""Project-bound Desk over SSH. The SSH command is constant; arguments travel as JSON."""

import argparse
from contextlib import closing, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys

from . import gpu, jobs, lessons
from .holds import check_command
from .model import now_time
from .store import connect, session_id

RECEIVER = 'exec "$HOME/.local/bin/desk" remote-receive'
READ = ('info', 'rules', 'route', 'skill', 'lessons')
TASKS = ('tasks', 'run', 'status', 'tail', 'claim', 'handoff', 'done')
MAX_REQUEST = 65536


def register(sub):
    p = sub.add_parser('remote', help='查询工作空间，或通过 SSH 在目标机执行 Desk 任务')
    p.add_argument('target', help='list 或已登记的工作空间别名')
    p.add_argument('action', nargs='?', choices=READ + TASKS)
    p.add_argument(
        'values',
        nargs=argparse.REMAINDER,
        help='run 任务键 [--lock 名称] [--gpu-free-mib 数值] -- 程序 参数…',
    )
    sub.add_parser('remote-receive', help='供远端 Desk 通过标准输入调用')


def token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}', value):
        raise ValueError('工作空间、设备名或任务键无效')
    return value


def config():
    path = Path.home() / '.config/agent-desk/remote.json'
    if not path.exists():
        raise ValueError('请先配置 ~/.config/agent-desk/remote.json，参见 docs/REMOTE.md')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('remote.json 须为本人拥有的普通文件，权限 600')
    data = json.loads(path.read_text(encoding='utf-8'))
    if (
        not isinstance(data, dict)
        or data.get('version') != 1
        or not all(isinstance(data.get(k), dict) for k in ('roots', 'targets'))
    ):
        raise ValueError('remote.json 格式无效')
    token(data.get('device'))
    return data


def guard(db, command):
    match = check_command(command, db.execute('SELECT * FROM holds').fetchall(), now_time())
    if match:
        raise ValueError(f'Desk 保护规则已拦截操作（{match.id}）')


def ssh(target, request):
    host = target.get('host')
    if not isinstance(host, str) or not re.fullmatch(
        r'(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*', host
    ):
        raise ValueError('请指定 SSH 别名或 user@host')
    command = [
        'ssh',
        '-T',
        '-oBatchMode=yes',
        '-oConnectTimeout=8',
        '-oStrictHostKeyChecking=yes',
        '-oClearAllForwardings=yes',
        '-oForwardAgent=no',
        '-oForwardX11=no',
        '-oServerAliveInterval=10',
        '-oServerAliveCountMax=2',
    ]
    if 'identity' in target:
        key = Path(target['identity']).expanduser()
        if not key.is_absolute() or not key.is_file():
            raise ValueError('专用 SSH 身份文件不可用')
        command += [
            '-oIdentitiesOnly=yes',
            '-oIdentityAgent=none',
            '-oControlPath=none',
            '-oPreferredAuthentications=publickey',
            '-i',
            str(key),
        ]
    command += ['--', host, RECEIVER]
    payload = json.dumps(request, ensure_ascii=False).encode()
    if len(payload) > MAX_REQUEST:
        raise ValueError('请求超出 64 KiB')
    with closing(connect()) as db:
        guard(db, 'ssh ' + host + ' ' + shlex.join(request['args']))
    try:
        proc = subprocess.run(command, input=payload, stdout=subprocess.PIPE, timeout=45)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('SSH 超时，执行状态未知，请按原任务键查询 status，勿重新派发') from exc
    if proc.returncode:
        raise ValueError(
            f'SSH 或远端命令失败（{proc.returncode}），未在本地执行。提交结果请按原键查询 status'
        )
    reply = json.loads(proc.stdout)
    if not isinstance(reply, dict) or any(
        reply.get(k) != request[k] for k in ('device', 'project', 'action')
    ):
        raise ValueError('响应与目标不一致，执行结果未知')
    return reply


def root_for(cfg, project):
    item = cfg['roots'].get(project)
    if not isinstance(item, dict) or not isinstance(item.get('path'), str):
        raise ValueError('目标未登记该项目')
    path = Path(item['path']).expanduser()
    if not path.is_absolute() or not path.is_dir() or path.resolve() != path or path == Path('/'):
        raise ValueError('项目目录不存在或实际路径已改变')
    marker = item.get('marker')
    if not isinstance(marker, str) or marker in ('', '.', '..') or '/' in marker:
        raise ValueError('缺少合法项目标记')
    if not (path / marker).exists() or (path / marker).is_symlink():
        raise ValueError('项目标记不匹配，已停止')
    return path


def task(db, project, root, action, values):
    from . import cli

    if action == 'tasks':
        if values:
            raise ValueError('tasks 不接受参数')
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_tasks'"
        ).fetchone():
            return []
        return [
            dict(r)
            for r in db.execute(
                'SELECT r.request_id AS key,r.ticket,t.created_at,t.end_kind FROM remote_tasks r '
                'JOIN tickets t ON t.id=r.ticket WHERE r.project=? AND t.dir=? AND t.project=? '
                'ORDER BY r.rowid DESC LIMIT 20',
                (project, str(root), project),
            )
        ]
    if not values or (action not in ('run', 'handoff', 'done') and len(values) != 1):
        raise ValueError('需要一个任务键')
    key = token(values[0])
    if action in ('handoff', 'done') and (len(values) != 2 or not values[1].strip()):
        raise ValueError('请提供任务键和说明')
    now = now_time()
    db.execute('BEGIN IMMEDIATE')
    db.execute(
        'CREATE TABLE IF NOT EXISTS remote_tasks('
        'project TEXT, request_id TEXT, ticket TEXT UNIQUE, digest TEXT, '
        'PRIMARY KEY(project,request_id))'
    )
    row = db.execute(
        'SELECT ticket,digest FROM remote_tasks WHERE project=? AND request_id=?', (project, key)
    ).fetchone()
    if action == 'run':
        digest = hashlib.sha256(json.dumps(values).encode()).hexdigest()
        if row and row['digest'] != digest:
            raise ValueError('此键已用于其他参数，未执行')
    if row:
        ident = row['ticket']
        ticket = cli.require_ticket(db, ident)
        if ticket['dir'] != str(root) or ticket['project'] != project:
            raise ValueError('工单目录或项目与登记不符')
    elif action == 'run':
        if '--' not in values or not values[values.index('--') + 1 :]:
            raise ValueError('用法：run 任务键 [资源选项] -- 程序 参数…')
        split = values.index('--')
        opts = argparse.ArgumentParser(prog='desk remote run', allow_abbrev=False)
        opts.add_argument('--lock', action='append', default=[], type=cli.lock_argument)
        opts.add_argument('--accept', type=cli.check_name)
        opts.add_argument('--mem', default=None if sys.platform == 'darwin' else '3G')
        opts.add_argument('--revision')
        gpu.options(opts)
        run = opts.parse_args(values[1:split])
        run.command, run.program = 'run', values[split + 1 :]
        run.name, run.stall_min, run.notify, run.no_wait = key, None, False, True
        if run.revision:
            revision = subprocess.run(
                ['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True
            )
            if revision.returncode or revision.stdout.strip() != run.revision:
                raise ValueError('提交版本不匹配，未执行')
        gpu.configure(run)
        if len({s.split(':')[0] for s in run.lock}) != len(run.lock):
            raise ValueError('资源锁不能重复')
        guard(db, shlex.join(run.program))
        new = argparse.Namespace(dir=str(root), project=project, after=None, title='SSH · ' + key)
        with redirect_stdout(io.StringIO()) as captured:
            cli.cmd_add(db, new, now)
        ident = captured.getvalue().strip()
        cli.cmd_claim(
            db, argparse.Namespace(id=ident, session=session_id(), ttl='2h', force=False), now
        )
        db.execute('INSERT INTO remote_tasks VALUES(?,?,?,?)', (project, key, ident, digest))
        ticket = cli.require_ticket(db, ident)
        if ticket['dir'] != str(root) or not root.is_dir():
            raise ValueError('工作目录发生变化')
        if run.accept:
            run.program = [
                str(Path.home() / '.local/bin/desk'),
                'accept',
                ident,
                '--name',
                run.accept,
                '--test',
                shlex.join(run.program),
            ]
        run.require_directory = True
        # start_job commits the task key, ticket and job together before returning.
        with redirect_stdout(io.StringIO()):
            code = jobs.start_job(db, run, ticket, now)
        if code:
            raise ValueError(f'{ident} 启动异常，请按原键查询 status')
    else:
        raise ValueError('此项目没有对应任务键，未执行任何任务')
    if action in ('claim', 'handoff', 'done'):
        args = argparse.Namespace(
            id=ident, session=session_id(), ttl='2h', force=False, note=values[-1], command=action
        )
        if action != 'claim':
            cli.check_owner(db, ident)
        if action == 'done':
            cli.ensure_idle(db, ident)
            last = db.execute(
                'SELECT exit_code FROM jobs WHERE ticket_id=? ORDER BY id DESC LIMIT 1', (ident,)
            ).fetchone()
            if not last or last['exit_code'] != 0:
                raise ValueError('最后一次后台任务未成功，不能远端关单')
        cli.COMMANDS[action](db, args, now)
    if action == 'status':
        jobs.sync_jobs(db, now_time(), ident)
    ticket = cli.require_ticket(db, ident)
    job = db.execute(
        'SELECT * FROM jobs WHERE ticket_id=? ORDER BY id DESC LIMIT 1', (ident,)
    ).fetchone()
    handoff = db.execute(
        "SELECT text FROM events WHERE ticket_id=? AND kind='handoff' " "ORDER BY id DESC LIMIT 1",
        (ident,),
    ).fetchone()
    result = dict(
        key=key,
        ticket=ident,
        job=job['id'],
        status=jobs.job_status(job),
        exit_code=job['exit_code'],
        claimed=bool(ticket['claim_session']),
        mine=ticket['claim_session'] == session_id(),
        end=ticket['end_kind'],
        handoff=handoff[0] if handoff else None,
    )
    if action == 'run':
        result['reused'] = bool(row)
    if action == 'tail':
        path = Path(job['log_dir']) / 'out.log'
        if not path.is_file() or path.is_symlink():
            raise ValueError('日志尚不可用')
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 16384))
            result['log'] = stream.read(16384).decode(errors='replace')
    return result


def receive(cfg, request):
    if not isinstance(request, dict) or request.get('device') != cfg['device']:
        raise ValueError('目标设备不匹配')
    project = token(request.get('project'))
    root = root_for(cfg, project)
    action, args = request.get('action'), request.get('args')
    if not isinstance(args, list) or any(not isinstance(x, str) or '\0' in x for x in args):
        raise ValueError('参数格式无效')
    os.environ['DESK_SESSION_ID'] = 'remote-' + token(request.get('session'))
    os.environ['PATH'] = os.pathsep.join(
        [
            str(Path.home() / '.local/bin'),
            '/opt/homebrew/bin',
            '/usr/local/bin',
            os.environ.get('PATH', os.defpath),
        ]
    )
    if action in TASKS or action == 'lessons':
        with closing(connect()) as db, db:
            if action == 'lessons':
                if len(args) > 1:
                    raise ValueError('仅接受一个检索词')
                query = argparse.Namespace(
                    project=project, query=args[0] if args else '', all=False, json=True
                )
                with redirect_stdout(io.StringIO()) as output:
                    lessons.lessons(db, query, now_time())
                result = [
                    {k: v for k, v in item.items() if k not in ('report', 'sha256')}
                    for item in json.loads(output.getvalue())[:10]
                ]
            else:
                result = task(db, project, root, action, args)
    elif action in READ:
        from .remote_scope import scope

        result = scope(root, action, args)
    else:
        raise ValueError('未知操作')
    return dict(device=cfg['device'], project=project, root=str(root), action=action, result=result)


def main(args):
    cfg = config()
    if args.command == 'remote-receive':
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise ValueError('请求超出 64 KiB')
        result = receive(cfg, json.loads(raw))
    elif args.target == 'list':
        if args.action or args.values:
            raise ValueError('list 不接受其他参数')
        result = dict(
            device=cfg['device'],
            local=list(cfg['roots']),
            remote={key: [v['device'], v['project']] for key, v in cfg['targets'].items()},
        )
    else:
        target = cfg['targets'].get(token(args.target))
        if not isinstance(target, dict) or not args.action:
            raise ValueError('请用 desk remote list 确认目标，并指定操作')
        session = hashlib.sha256((cfg['device'] + '|' + session_id()).encode()).hexdigest()[:24]
        request = dict(
            device=token(target.get('device')),
            project=token(target.get('project')),
            action=args.action,
            args=args.values,
            session=session,
        )
        result = ssh(target, request)
    print(json.dumps(result, ensure_ascii=False, indent=2))
