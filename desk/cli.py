"""desk 命令行。"""
from contextlib import closing
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from . import gpu, lessons, remote, workflow
from .model import duration, end_date, now_time, parse_time, resolve_project, stamp
from .store import connect, event, get_ticket, home, session_id, ticket_info
from . import guidance


class DeskError(Exception):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def positive_minutes(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError(f'分钟数 {value} 无效，期望正整数')
    return number


def history_limit(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f'--limit {value} 无效，期望整数 ≥ 1')
    return number


def lock_argument(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9_-]+(?::[0-9]+)?', value):
        raise argparse.ArgumentTypeError(f'资源锁 {value} 无效，期望名字或名字:正整数')
    if ':' in value and int(value.split(':')[1]) <= 0:
        raise argparse.ArgumentTypeError(f'资源锁 {value} 无效，名额须为正整数')
    return value


def capacity_name(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise argparse.ArgumentTypeError(f'资源锁 {value} 无效，期望名字')
    return value


def capacity_count(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError(f'名额 {value} 无效，期望正整数')
    return number


def cmd_capacity(args: Any) -> None:
    from .jobs import lock_holders, read_capacities, set_capacity
    if args.name is None:
        if args.count is not None or args.reset:
            raise DeskError('设置或重置名额需要指定资源锁名字', 2)
        values = read_capacities()
        names = set(values)
        for path in (home() / 'locks').glob('*'):
            match = re.fullmatch(r'([A-Za-z0-9_-]+)\.[0-9]+\.(lock|holder)', path.name)
            if match:
                names.add(match[1])
        for name in sorted(names):
            print(f'{name}: {values.get(name, 1)} 个位，已占 {len(lock_holders(name))} 个')
        return
    if args.reset == (args.count is not None):
        raise DeskError('请指定正整数名额或 --reset，二者只能选一个', 2)
    set_capacity(args.name, args.count)


def check_name(value: str) -> str:
    if not re.fullmatch(r'[\w.-]{1,64}', value):
        raise argparse.ArgumentTypeError('验收项名称应为 1～64 个字母、数字、汉字、点、下划线或短横线')
    return value


def acceptance_options(a):
    gpu.options(a)
    a.add_argument('id')
    a.add_argument('--name', type=check_name, default='default')
    a.add_argument('--lock', type=capacity_name, action='append', default=[])
    a.add_argument('--test', action='append', default=[])
    a.add_argument('--timeout', type=int, default=1800, help='每条命令超时秒数')


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='desk')
    sub = p.add_subparsers(dest='command', required=True)
    remote.register(sub)
    a = sub.add_parser('add')
    a.add_argument('title')
    a.add_argument('--project')
    a.add_argument('--dir', default=os.getcwd())
    a.add_argument('--after')
    a.add_argument('--parent', help='归入父工单')
    a.add_argument('--needs', action='append', default=[], help='必须成功完成的前置工单，可重复')
    a.add_argument('--check', type=check_name, action='append', default=[], help='要求通过的验收项，可重复')
    guidance.options(a)
    a = sub.add_parser('model', help='查看或设置工单的 Codex 模型建议，不启动代理')
    a.add_argument('id')
    guidance.options(a)
    a.add_argument('--clear', action='store_true', help='移除分级和风险项')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('plan', help='查看子工单、未满足的依赖和验收项')
    a.add_argument('id')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('route', help='按工作目录和任务检索最多三个技能或参考入口')
    a.add_argument('query')
    a.add_argument('--cwd', default=os.getcwd())
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('govern', help='检查索引引用并评测技能路由')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('learn', help='把明确的经验关联到最新通过的验收报告')
    a.add_argument('id')
    a.add_argument('--name', type=check_name, default='default')
    a.add_argument('--when', required=True, help='适用条件')
    a.add_argument('--action', required=True, help='经复核的做法')
    a = sub.add_parser('lessons', help='按项目或关键词检索经验')
    a.add_argument('--project')
    a.add_argument('--query')
    a.add_argument('--all', action='store_true', help='包括已失效的建议')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('gpu', help='查看 NVIDIA 显存或 macOS 系统内存')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('dispatch', help='调用 Codex 工作进程并按验收结果自动升级')
    a.add_argument('--task', required=True, help='主代理明确授权的独立任务')
    a.add_argument('--worker-context', choices=('local', 'full'), default='local',
                   help='本地精简模式，依赖插件、应用或 MCP 时选 full')
    a.add_argument('--worker-timeout', type=int, default=900)
    a.set_defaults(build=[], pending=[])
    acceptance_options(a)
    a = sub.add_parser('accept', help='在当前目录运行 codex-accept，将结果写回工单')
    acceptance_options(a)
    a.add_argument('--build', action='append', default=[])
    a.add_argument('--pending', action='append', default=[])
    a = sub.add_parser('checks', help='查看验收历史、排队时间与首次通过率')
    a.add_argument('id', nargs='?')
    a.add_argument('--project')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('edit')
    a.add_argument('id')
    a.add_argument('--title')
    a.add_argument('--project')
    a = sub.add_parser('run')
    gpu.options(a)
    a.add_argument('id')
    a.add_argument('--name')
    a.add_argument('--mem', help='Linux systemd 内存上限，默认 3G')
    a.add_argument('--no-wait', action='store_true')
    a.add_argument('--stall-min', type=positive_minutes)
    a.add_argument('--lock', action='append', type=lock_argument, default=[])
    a.add_argument('--notify', action='store_true')
    a = sub.add_parser('lock', help='只在一条命令运行期间持有资源锁')
    a.add_argument('lock', type=lock_argument)
    a = sub.add_parser('capacity', help='查看或设置资源锁全局名额')
    a.add_argument('name', nargs='?', type=capacity_name)
    a.add_argument('count', nargs='?', type=capacity_count)
    a.add_argument('--reset', action='store_true')
    a = sub.add_parser('watch')
    a.add_argument('--stall-min', type=positive_minutes, default=20)
    a.add_argument('--idle-min', type=positive_minutes, default=30)
    a.add_argument('--answer-min', type=positive_minutes, default=30)
    a.add_argument('--subagent-stall-min', type=positive_minutes, default=20)
    a.add_argument('--queue-min', type=positive_minutes, default=30)
    a = sub.add_parser('status')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('job-exec')
    gpu.options(a)
    a.add_argument('job_id', type=int)
    a = sub.add_parser('jobs')
    a.add_argument('id', nargs='?')
    a = sub.add_parser('show')
    a.add_argument('id')
    a = sub.add_parser('list')
    a.add_argument('--all', action='store_true',
                   help='含已结束的；只看已结束的用 desk history')
    a.add_argument('--project')
    a = sub.add_parser('history', help='查看已结束的工单')
    a.add_argument('--project')
    a.add_argument('--limit', type=history_limit, default=20,
                   help='最多显示的条数（默认 20，须 ≥ 1）')
    a.add_argument('--all', action='store_true', help='显示全部已结束的工单，不限条数')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('asks')
    a.add_argument('--cwd', default=os.getcwd())
    a.add_argument('--project')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('ask')
    a.add_argument('id')
    a.add_argument('text')
    a.add_argument('--rec', required=True)
    a.add_argument('--opt', action='append', default=[])
    a.add_argument('--stop', action='append', default=[],
                   choices=['car', 'push', 'delete', 'rules', 'holdout', 'sandbox'])
    a = sub.add_parser('autopilot')
    actions = a.add_subparsers(dest='action', required=True)
    b = actions.add_parser('on')
    b.add_argument('--until')
    b.add_argument('--project', action='append', default=[])
    b.add_argument('--max-continues', type=positive_minutes, default=50)
    actions.add_parser('off')
    b = actions.add_parser('status')
    b.add_argument('--json', action='store_true')
    a = sub.add_parser('autos')
    a.add_argument('--json', action='store_true')
    a = sub.add_parser('confirm-auto')
    a.add_argument('qid', type=int)
    a = sub.add_parser('reanswer')
    a.add_argument('qid', type=int)
    a.add_argument('text')
    a = sub.add_parser('answer')
    a.add_argument('id')
    a.add_argument('text')
    a.add_argument('--via-form', action='store_true', help=argparse.SUPPRESS)
    a = sub.add_parser('report')
    a.add_argument('id')
    a.add_argument('state', choices=['ready', 'blocked', 'waiting', 'progress'])
    a.add_argument('--note', default='')
    a = sub.add_parser('claim')
    a.add_argument('id')
    a.add_argument('--session', default=session_id())
    a.add_argument('--ttl', default='2h')
    a.add_argument('--force', action='store_true')
    a = sub.add_parser('handoff')
    a.add_argument('id')
    a.add_argument('--note', required=True)
    for name in ('release', 'done'):
        a = sub.add_parser(name)
        a.add_argument('id')
        if name == 'done':
            a.add_argument('--note', default='')
    a = sub.add_parser('drop')
    a.add_argument('id')
    a.add_argument('--reason', required=True)
    a = sub.add_parser('log')
    a.add_argument('id')
    a.add_argument('text')
    a = sub.add_parser('brief')
    a.add_argument('--cwd', default=os.getcwd())
    a = sub.add_parser('project')
    s = a.add_subparsers(dest='action', required=True)
    b = s.add_parser('add')
    b.add_argument('name')
    b.add_argument('paths', nargs='+')
    s.add_parser('list')
    a = sub.add_parser('focus')
    a.add_argument('project', nargs='?')
    a.add_argument('--until')
    a.add_argument('--clear', action='store_true')
    a = sub.add_parser('park')
    a.add_argument('project')
    a.add_argument('--until', required=True)
    a = sub.add_parser('unpark')
    a.add_argument('project')
    a = sub.add_parser('hold')
    s = a.add_subparsers(dest='action', required=True)
    b = s.add_parser('add')
    b.add_argument('id')
    b.add_argument('--name', required=True)
    b.add_argument('--host', action='append', required=True)
    b.add_argument('--reason', required=True)
    b.add_argument('--source', default='')
    s.add_parser('list')
    b = s.add_parser('lift')
    b.add_argument('id')
    b.add_argument('--for', dest='period')
    b = s.add_parser('on')
    b.add_argument('id')
    a = sub.add_parser('memory-lint')
    a.add_argument('files', nargs='+')
    a = sub.add_parser('memory-check')
    a.add_argument('--root', default='~/.claude/projects')
    a.add_argument('--report-dir', default='~/.local/state/agent-desk/logs/memory-check')
    a = sub.add_parser('hook')
    a.add_argument('kind', choices=['session-start', 'pre-bash', 'post-write', 'stop'])
    sub.add_parser('mcp')
    return p


def require_ticket(db: Any, ident: str, open_only: bool = False) -> Any:
    ticket = get_ticket(db, ident)
    if not ticket:
        raise DeskError(f'找不到工单：{ident}', 4)
    if open_only and ticket['ended_at']:
        raise DeskError(f'工单已结束：{ident}', 3)
    return ticket


def cmd_add(db: Any, args: Any, now: datetime) -> None:
    if args.after:
        require_ticket(db, args.after)
    path = os.path.realpath(os.path.expanduser(args.dir))
    project = args.project or resolve_project(path, db.execute('SELECT * FROM projects'))
    git = subprocess.run(
        ['git', '-C', path, 'rev-parse', 'HEAD'], capture_output=True, text=True
    )
    number = db.execute(
        'SELECT COALESCE(MAX(CAST(SUBSTR(id,3) AS INTEGER)),0)+1 FROM tickets'
    ).fetchone()[0]
    ident = f'T-{number:04d}'
    db.execute(
        'INSERT INTO tickets(id,title,project,dir,start_commit,after_id,created_at) '
        'VALUES(?,?,?,?,?,?,?)',
        (ident, args.title, project, path, git.stdout.strip() if git.returncode == 0 else None,
         args.after, stamp(now)),
    )
    workflow.configure(db, ident, args, now)
    event(db, now, ident, 'add', args.title)
    if getattr(args, 'level', None) or getattr(args, 'risk', None):
        guidance.save(db, ident, args, now)
    print(ident)


def cmd_edit(db: Any, args: Any, now: datetime) -> None:
    if args.title is None and args.project is None:
        raise DeskError('至少需要 --title 或 --project', 2)
    ticket = require_ticket(db, args.id)
    changes = []
    for field in ('title', 'project'):
        value = getattr(args, field)
        if value is not None:
            db.execute(f'UPDATE tickets SET {field}=? WHERE id=?', (value, args.id))
            changes.append(f'{field}: {ticket[field]}→{value}')
    event(db, now, args.id, 'edit', '；'.join(changes))


def cmd_show(db: Any, args: Any, now: datetime) -> None:
    ticket = require_ticket(db, args.id)
    info = ticket_info(db, ticket, now)
    dependency = get_ticket(db, ticket['after_id']) if ticket['after_id'] else None
    dependency_text = (
        f"{ticket['after_id']}（{dependency['title']}）" if dependency else ticket['after_id']
    )
    question = info['question']
    question_text = f"{question['text']}（推荐：{question['rec']}）" if question else None
    fields = [
        ('标题', ticket['title']), ('项目', ticket['project']), ('目录', ticket['dir']),
        ('起点提交', ticket['start_commit']), ('阶段', info['stage']), ('问题', question_text),
        ('报告', f"{ticket['report_state'] or ''} {ticket['report_note'] or ''}"),
        ('认领', f"{ticket['claim_session'] or ''} {ticket['claim_until'] or ''}"),
        ('依赖', dependency_text),
    ]
    for label, value in fields:
        print(f'{label}：{value or "无"}')
    last = db.execute("SELECT ts,text FROM events WHERE ticket_id=? AND kind='handoff' "
                      "ORDER BY id DESC LIMIT 1", (args.id,)).fetchone()
    if last:
        print(f"上次交接（{last['ts']}）{last['text']}")
    workflow.describe(db, args.id)
    from .routing import ticket_hint
    hint = ticket_hint(ticket)
    if hint:
        print(hint)
    from .jobs import job_line, job_status
    jobs = db.execute(
        'SELECT * FROM jobs WHERE ticket_id=? ORDER BY id DESC LIMIT 5', (args.id,)
    ).fetchall()
    for job in jobs:
        print(job_line(job, now))
    if jobs and job_status(jobs[0]) != '成功' and jobs[0]['ended_at']:
        print(f"恢复前先查：git -C {ticket['dir']} status / log、远端分支、"
              f"任务日志 {jobs[0]['log_dir']}；确认上次对外动作（推送、写车、发消息）"
              '是否已完成再重做。')
    rows = db.execute(
        'SELECT * FROM events WHERE ticket_id=? ORDER BY id DESC LIMIT 10', (args.id,)
    )
    for row in rows:
        print(f"{row['ts']} {row['kind']} {row['text']}")


def cmd_jobs(db: Any, args: Any, now: datetime) -> None:
    from .jobs import job_line
    if args.id:
        require_ticket(db, args.id)
    rows = db.execute(
        'SELECT * FROM jobs WHERE (? IS NULL OR ticket_id=?) ORDER BY id DESC',
        (args.id, args.id),
    )
    for row in rows:
        print(job_line(row, now))


def cmd_list(db: Any, args: Any, now: datetime) -> None:
    rows = db.execute('SELECT * FROM tickets').fetchall()
    entries = [
        ticket_info(db, row, now) for row in rows
        if (args.all or not row['ended_at'])
        and (not args.project or row['project'] == args.project)
    ]
    order = ['ask', 'answered', 'review', 'blocked', 'running', 'waiting', 'idle',
             'done', 'dropped']
    for item in sorted(entries, key=lambda x: (order.index(x['stage']), x['ticket']['id'])):
        ticket = item['ticket']
        label = '已答待处理' if item['stage'] == 'answered' else item['stage']
        print(f"{label} {ticket['id']} {ticket['project']} {ticket['title']}")


def cmd_history(db: Any, args: Any, now: datetime) -> None:
    rows = db.execute(
        "SELECT * FROM tickets WHERE ended_at IS NOT NULL AND ended_at != '' "
        'AND (? IS NULL OR project=?)', (args.project, args.project),
    ).fetchall()
    rows.sort(key=lambda row: parse_time(row['ended_at']), reverse=True)
    selected = rows if args.all else rows[:args.limit]
    entries = [
        {'id': row['id'], 'project': row['project'], 'title': row['title'],
         'stage': ticket_info(db, row, now)['stage'], 'ended_at': row['ended_at']}
        for row in selected
    ]
    if args.json:
        print(json.dumps(entries, ensure_ascii=False))
        return
    if not entries:
        print('没有已结束的工单')
        return
    labels = {'done': '完成', 'dropped': '已放弃'}
    for item in entries:
        date = parse_time(item['ended_at']).astimezone().strftime('%Y-%m-%d')
        print(f"{date} {labels[item['stage']]} {item['id']} {item['project']} {item['title']}")
    remaining = len(rows) - len(selected)
    if remaining:
        print(f'还有 {remaining} 件更早的，用 --limit 或 --all 查看')


def cmd_asks(db: Any, args: Any, now: datetime) -> None:
    from .brief import current_project
    current = current_project(db, args.cwd, now)
    parked = {row['project'] for row in db.execute('SELECT * FROM parks')
              if parse_time(row['until']) > now}
    entries = []
    for ticket in db.execute('SELECT * FROM tickets WHERE ended_at IS NULL'):
        if (args.project and ticket['project'] != args.project) or (
                not args.project and ticket['project'] in parked):
            continue
        info = ticket_info(db, ticket, now)
        if info['stage'] == 'ask':
            question = info['question']
            entries.append({'id': ticket['id'], 'title': ticket['title'],
                            'project': ticket['project'], 'question': question['text'],
                            'rec': question['rec'], 'options': json.loads(question['options_json']),
                            'asked_at': question['asked_at']})
    entries.sort(key=lambda item: (item['project'] != current, item['asked_at'], item['id']))
    if args.json:
        print(json.dumps(entries, ensure_ascii=False))
    else:
        for item in entries:
            print(f"{item['id']} {item['project']} {item['title']}：{item['question']}"
                  f"（推荐：{item['rec']}）")


def cmd_ask(db: Any, args: Any, now: datetime) -> None:
    from .autopilot import active, covered, hard_stop
    ticket = require_ticket(db, args.id, True)
    value = active(db, now)
    enabled = bool(value and covered(value, ticket['project']))
    stop = hard_stop(args.text, args.rec, args.opt, getattr(args, 'stop', [])) if enabled else None
    ts = stamp(now)
    db.execute(
        "UPDATE questions SET answered_at=?,answer='(被新问题替换)' "
        'WHERE ticket_id=? AND answered_at IS NULL', (ts, args.id)
    )
    question = db.execute(
        'INSERT INTO questions(ticket_id,text,rec,options_json,asked_at) VALUES(?,?,?,?,?)',
        (args.id, args.text, args.rec, json.dumps(args.opt, ensure_ascii=False), ts),
    )
    event(db, now, args.id, 'ask', args.text)
    if enabled and not stop:
        db.execute('UPDATE questions SET answered_at=?,answer=?,auto=1 '
                   'WHERE ticket_id=? AND answered_at IS NULL',
                   (ts, args.rec, args.id))
        event(db, now, args.id, 'auto-answer', args.rec)
        print(f'自动档：已按推荐回答「{args.rec}」，请照此继续。')
    elif stop:
        event(db, now, args.id, 'auto-hard-stop', str(question.lastrowid))
        print(f'硬停点（{stop}）：等用户回答，先做别的事。')


def cmd_answer(db: Any, args: Any, now: datetime) -> None:
    require_ticket(db, args.id, True)
    cur = db.execute(
        'UPDATE questions SET answered_at=?,answer=? WHERE ticket_id=? AND answered_at IS NULL',
        (stamp(now), args.text, args.id),
    )
    if not cur.rowcount:
        raise DeskError('没有未回答的问题', 3)
    event(db, now, args.id, 'answer', args.text)
    if args.via_form:
        event(db, now, args.id, 'log', '通过会话表单回答')


def cmd_report(db: Any, args: Any, now: datetime) -> None:
    require_ticket(db, args.id, True)
    if args.state == 'ready':
        workflow.guard(db, args.id, review=True)
    db.execute('UPDATE tickets SET report_state=?,report_note=?,report_at=? WHERE id=?',
               (args.state, args.note, stamp(now), args.id))
    event(db, now, args.id, 'report', args.note or args.state)


def ensure_idle(db, ident):
    if workflow.active_check(db, ident) or db.execute(
            'SELECT 1 FROM jobs WHERE ticket_id=? AND ended_at IS NULL', (ident,)).fetchone():
        raise DeskError('还有后台任务或验收未结束，暂不能交接或更换认领人', 3)


def check_owner(db, ident, *, open_only=True):
    """调用者已持有 BEGIN IMMEDIATE，检查与写入不可分割。"""
    ticket = require_ticket(db, ident, open_only)
    if ticket['ended_at']:
        return ticket
    owner = ticket['claim_session']
    if owner and owner != session_id():
        raise DeskError('工单属于其他会话，请等待交接或到期后重新认领', 3)
    if not owner and db.execute(
            "SELECT 1 FROM events WHERE ticket_id=? AND kind='handoff' LIMIT 1",
            (ident,)).fetchone():
        raise DeskError('交接工单需先用 desk claim 认领', 3)
    return ticket


def cmd_handoff(db, args, now):
    if not args.note.strip():
        raise DeskError('请填写交接说明', 2)
    if not require_ticket(db, args.id, True)['claim_session']:
        raise DeskError('请先认领工单', 3)
    ensure_idle(db, args.id)
    db.execute("UPDATE tickets SET claim_session=NULL,claim_until=NULL,report_state=NULL,"
               "report_note=NULL,report_at=NULL WHERE id=?", (args.id,))
    event(db, now, args.id, 'handoff', args.note.strip())


def cmd_claim(db: Any, args: Any, now: datetime) -> None:
    ticket = require_ticket(db, args.id, True)
    workflow.guard(db, args.id)
    if args.session == 'default' and os.environ.get('CLAUDECODE'):
        raise DeskError('Claude 会话缺少独立标识，请恢复会话以加载 SessionStart 配置', 3)
    if not args.session.strip():
        raise DeskError('会话标识不能为空', 2)
    if ticket['claim_session'] != args.session:
        ensure_idle(db, args.id)
    if (ticket['claim_session'] and ticket['claim_session'] != args.session
            and ticket['claim_until'] and parse_time(ticket['claim_until']) > now
            and not args.force):
        raise DeskError('工单已被其他会话认领', 3)
    db.execute('UPDATE tickets SET claim_session=?,claim_until=? WHERE id=?',
               (args.session, stamp(now + duration(args.ttl)), args.id))
    event(db, now, args.id, 'claim')


def cmd_release(db: Any, args: Any, now: datetime) -> None:
    ensure_idle(db, args.id)
    db.execute('UPDATE tickets SET claim_session=NULL,claim_until=NULL WHERE id=?', (args.id,))
    event(db, now, args.id, 'release')


def cmd_log(db: Any, args: Any, now: datetime) -> None:
    require_ticket(db, args.id, True)
    event(db, now, args.id, 'log', args.text)


def finish_ticket(db: Any, args: Any, now: datetime, kind: str, note: str) -> None:
    require_ticket(db, args.id, True)
    if kind == 'done':
        workflow.guard(db, args.id, review=True)
    elif workflow.active_check(db, args.id) or any(
            not get_ticket(db, child)['ended_at'] for child in workflow.edges(db, args.id, 'child')):
        raise DeskError('还有运行中的验收或未结束的子工单', 3)
    db.execute(
        'UPDATE tickets SET ended_at=?,end_kind=?,end_note=?,claim_session=NULL,'
        'claim_until=NULL WHERE id=?', (stamp(now), kind, note, args.id)
    )
    event(db, now, args.id, args.command, note)


def cmd_done(db: Any, args: Any, now: datetime) -> None:
    finish_ticket(db, args, now, 'done', args.note)


def cmd_drop(db: Any, args: Any, now: datetime) -> None:
    finish_ticket(db, args, now, 'dropped', args.reason)


def cmd_brief(db: Any, args: Any, now: datetime) -> None:
    from .brief import brief
    result = brief(db, args.cwd, now)
    event(db, now, None, 'brief', args.cwd)
    if result:
        print(result)


def cmd_project(db: Any, args: Any, now: datetime) -> None:
    if args.action == 'list':
        for row in db.execute('SELECT * FROM projects ORDER BY name'):
            print(f"{row['name']} {', '.join(json.loads(row['prefixes_json']))}")
    else:
        paths = [os.path.realpath(os.path.expanduser(path)) for path in args.paths]
        db.execute('INSERT OR REPLACE INTO projects VALUES(?,?)',
                   (args.name, json.dumps(paths, ensure_ascii=False)))
        event(db, now, None, 'project add', args.name)


def cmd_focus(db: Any, args: Any, now: datetime) -> None:
    if args.clear:
        if args.project or args.until:
            raise DeskError('--clear 不能与项目或日期同时使用', 2)
        db.execute("DELETE FROM kv WHERE key='focus'")
    else:
        if not args.project:
            raise DeskError('需要项目名', 2)
        value = {'project': args.project,
                 'until': stamp(end_date(args.until, now)) if args.until else None}
        db.execute("INSERT OR REPLACE INTO kv VALUES('focus',?)",
                   (json.dumps(value, ensure_ascii=False),))
    event(db, now, None, 'focus', args.project or 'clear')


def cmd_park(db: Any, args: Any, now: datetime) -> None:
    db.execute('INSERT OR REPLACE INTO parks VALUES(?,?)',
               (args.project, stamp(end_date(args.until, now))))
    event(db, now, None, 'park', args.project)


def cmd_unpark(db: Any, args: Any, now: datetime) -> None:
    db.execute('DELETE FROM parks WHERE project=?', (args.project,))
    event(db, now, None, 'unpark', args.project)


def cmd_hold(db: Any, args: Any, now: datetime) -> None:
    from .holds import active
    if args.action == 'list':
        for row in db.execute('SELECT * FROM holds ORDER BY id'):
            status = '生效' if active(row, now) else '已解除'
            print(f"{row['id']} {row['name']} {status}")
        return
    if args.action == 'add':
        if db.execute('SELECT 1 FROM holds WHERE id=?', (args.id,)).fetchone():
            raise DeskError('hold 已存在', 3)
        db.execute(
            'INSERT INTO holds(id,name,hosts_json,reason,source,created_at) VALUES(?,?,?,?,?,?)',
            (args.id, args.name, json.dumps(args.host, ensure_ascii=False),
             args.reason, args.source, stamp(now)),
        )
    else:
        if not db.execute('SELECT 1 FROM holds WHERE id=?', (args.id,)).fetchone():
            raise DeskError('找不到 hold：' + args.id, 4)
        if args.action == 'on':
            db.execute('UPDATE holds SET lifted_until=NULL,lifted_forever=0 WHERE id=?', (args.id,))
        else:
            until = stamp(now + duration(args.period)) if args.period else None
            db.execute('UPDATE holds SET lifted_until=?,lifted_forever=? WHERE id=?',
                       (until, 0 if args.period else 1, args.id))
    event(db, now, None, 'hold ' + args.action, args.id)


def cmd_memory_lint(args: Any) -> None:
    from .memlint import lint_file
    paths = [Path(name).expanduser() for name in args.files]
    for path in paths:
        if not path.is_file():
            raise DeskError(f'找不到文件：{path}', 4)
    failed = False
    for name, path in zip(args.files, paths):
        for issue in lint_file(path, path.read_text(encoding='utf-8')):
            print(f'{name}: {issue}')
            failed = True
    if failed:
        raise DeskError('', 1)
    print('通过')


def cmd_memory_check(db: Any, args: Any, now: datetime) -> None:
    from .memlint import archive_candidates, lint_file
    root = Path(args.root).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f'memory 根目录不存在：{root}')
    directories = sorted(path for path in root.glob('*/memory') if path.is_dir())
    files = sorted(path for directory in directories for path in directory.glob('*.md'))
    problems = {path: issues for path in files
                if (issues := lint_file(path, path.read_text(encoding='utf-8')))}
    candidates = archive_candidates(files, now)
    lines = [f'# memory 体检 {now.astimezone().date()}', '', f'总条数：{len(files)}', '']
    for directory in directories:
        index = directory / 'MEMORY.md'
        size = index.stat().st_size if index.is_file() else 0
        lines.append(f'{directory}：{len(list(directory.glob("*.md")))} 条，索引 {size} 字节')
    lines.extend(['', '## 问题'])
    for path, issues in problems.items():
        lines.append(f'- {path}')
        lines.extend(f'  - {issue}' for issue in issues)
    if not problems:
        lines.append('无')
    lines.extend(['', '## 观察模式：如果打开自动归档，会移走这些条目'])
    lines.extend(f'- {path}' for path in candidates)
    if not candidates:
        lines.append('无')
    lines.append('本次没有移动任何文件。')
    report_dir = Path(args.report_dir).expanduser()
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / f'{now.astimezone().date()}.md'
    report.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if problems or candidates:
        ticket = db.execute(
            "SELECT id FROM tickets WHERE project=? AND title LIKE ? AND ended_at IS NULL "
            "ORDER BY id LIMIT 1", ('agent-desk', 'memory 周检%')
        ).fetchone()
        if ticket:
            ident = ticket['id']
        else:
            repo = Path(__file__).resolve().parents[1]
            cmd_add(db, argparse.Namespace(title='memory 周检', project='agent-desk',
                                           dir=str(repo), after=None), now)
            ident = db.execute('SELECT id FROM tickets ORDER BY rowid DESC LIMIT 1').fetchone()[0]
        question = f'按报告 {report} 精简或归档吗？（{len(problems)} 个文件有问题）'
        cmd_ask(db, argparse.Namespace(id=ident, text=question, rec='照做', opt=[]), now)
    else:
        print('memory 体检通过')
    print(report)



def cmd_autopilot(db: Any, args: Any, now: datetime) -> None:
    from .autopilot import active, config, make_report, summary, until_time
    value = config(db)
    if args.action == 'on':
        if value:
            make_report(db, value, now)
        until = until_time(args.until, now)
        if until <= now:
            raise ValueError(f'结束时间 {args.until} 无效，期望未来时间')
        value = {'until': stamp(until), 'projects': args.project,
                 'started_at': stamp(now), 'max_continues': args.max_continues}
        db.execute("INSERT OR REPLACE INTO kv VALUES('autopilot',?)",
                   (json.dumps(value, ensure_ascii=False),))
        print(f"自动档已开启，到 {until.astimezone():%Y-%m-%d %H:%M}")
    elif args.action == 'off':
        print(make_report(db, value, now) if value else '自动档未开启')
    else:
        on = bool(active(db, now))
        data = summary(db, value, now) if value else None
        result = {'on': on, 'until': value['until'] if on else None,
                  'projects': value['projects'] if on else [],
                  'auto': len(data['questions']) if data else 0,
                  'stuck': len(data['stuck']) if data else 0}
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f"自动档{'开启' if on else '关闭'}，到 {result['until'] or '无'}，"
                  f"覆盖 {', '.join(result['projects']) or '全部'}，"
                  f"自动决定 {result['auto']} 件，卡住 {result['stuck']} 件")


def cmd_autos(db: Any, args: Any, now: datetime) -> None:
    rows = db.execute('SELECT q.*,t.title FROM questions q JOIN tickets t ON t.id=q.ticket_id '
                      'WHERE q.auto=1 AND q.confirmed=0 ORDER BY q.id').fetchall()
    result = [{'qid': q['id'], 'ticket': q['ticket_id'], 'title': q['title'],
               'question': q['text'], 'answer': q['answer'],
               'options': json.loads(q['options_json']), 'rec': q['rec'],
               'answered_at': q['answered_at']} for q in rows]
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        for item in result:
            print(f"{item['qid']} {item['ticket']} {item['title']}：{item['question']} "
                  f"（已答：{item['answer']}）")


def cmd_confirm_auto(db: Any, args: Any, now: datetime) -> None:
    row = db.execute('SELECT * FROM questions WHERE id=? AND auto=1', (args.qid,)).fetchone()
    if not row:
        raise DeskError(f'找不到自动回答：{args.qid}', 4)
    if args.command == 'reanswer':
        require_ticket(db, row['ticket_id'], True)
        db.execute('UPDATE questions SET answer=?,answered_at=?,confirmed=1 WHERE id=?',
                   (args.text, stamp(now), args.qid))
        db.execute('UPDATE tickets SET report_at=NULL,report_state=NULL,claim_session=NULL,'
                   'claim_until=NULL WHERE id=?',
                   (row['ticket_id'],))
        event(db, now, row['ticket_id'], 'auto-overturned', f"{row['answer']} → {args.text}")
        event(db, now, row['ticket_id'], 'answer', args.text)
    else:
        db.execute('UPDATE questions SET confirmed=1 WHERE id=?', (args.qid,))

COMMANDS = {
    'model': guidance.command,
    'plan': workflow.plan, 'learn': lessons.learn, 'lessons': lessons.lessons,
    'add': cmd_add, 'edit': cmd_edit, 'show': cmd_show, 'list': cmd_list, 'ask': cmd_ask,
    'asks': cmd_asks, 'history': cmd_history,
    'answer': cmd_answer, 'report': cmd_report, 'claim': cmd_claim,
    'handoff': cmd_handoff, 'release': cmd_release, 'log': cmd_log, 'done': cmd_done, 'drop': cmd_drop,
    'brief': cmd_brief, 'project': cmd_project, 'focus': cmd_focus,
    'park': cmd_park, 'unpark': cmd_unpark, 'hold': cmd_hold, 'jobs': cmd_jobs,
    'memory-check': cmd_memory_check, 'autopilot': cmd_autopilot, 'autos': cmd_autos,
    'confirm-auto': cmd_confirm_auto, 'reanswer': cmd_confirm_auto,
}


def main() -> None:
    argv = sys.argv[1:]
    program = []
    if argv and argv[0] in ('run', 'job-exec', 'lock') and '--' in argv:
        index = argv.index('--')
        program = argv[index + 1:]
        argv = argv[:index]
    args = parser().parse_args(argv)
    if args.command == 'mcp':
        from .mcp import run
        run()
        return
    if args.command in ('run', 'job-exec', 'lock'):
        args.program = program
    if args.command == 'hook':
        from .hooks import run
        run(args.kind)
        return
    try:
        if args.command in ('remote', 'remote-receive'):
            remote.main(args)
            return
        if args.command in ('route', 'govern'):
            from .routing import run
            sys.exit(run(args))
        if args.command == 'watch':
            from .routing import watch as audit_catalog
            audit_catalog()
        if args.command == 'gpu':
            gpu.show(args.json)
            return
        if args.command in ('accept', 'dispatch', 'run', 'job-exec'):
            gpu.configure(args)
        if args.command == 'capacity':
            cmd_capacity(args)
            return
        if args.command == 'lock':
            from .jobs import execute_step
            if not args.program:
                raise DeskError('需要指定命令', 2)
            if 'DESK_JOB_ID' in os.environ:
                with closing(connect()) as db, db:
                    code = execute_step(db, args.lock, args.program)
            else:
                code = execute_step(None, args.lock, args.program)
            sys.exit(code)
        if args.command == 'memory-lint':
            cmd_memory_lint(args)
            return
        if args.command in ('asks', 'history'):
            path = home() / 'desk.db'
            if not path.exists():
                if args.json:
                    print('[]')
                elif args.command == 'history':
                    print('没有已结束的工单')
                return
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            try:
                db.row_factory = sqlite3.Row
                COMMANDS[args.command](db, args, now_time())
            finally:
                db.close()
            return
        if args.command == 'watch' and not (home() / 'desk.db').exists():
            return
        with closing(connect()) as db, db:
            now = now_time()
            if args.command == 'dispatch':
                from .dispatch import run
                sys.exit(run(db, args))
            if args.command in ('accept', 'checks'):
                from .acceptance import accept, checks
                if args.command == 'accept':
                    sys.exit(accept(db, args))
                checks(db, args)
                return
            if args.command in ('run', 'job-exec'):
                from .jobs import execute_job, start_job
                if args.program and args.program[0] == '--':
                    args.program = args.program[1:]
                if not args.program:
                    raise DeskError('需要指定命令', 2)
                if args.command == 'run':
                    names = [item.split(':')[0] for item in args.lock]
                    if len(names) != len(set(names)):
                        raise DeskError('资源锁名字不能重复', 2)
                    db.execute('BEGIN IMMEDIATE')
                    ticket = check_owner(db, args.id)
                    workflow.before_job(db, args)
                    code = start_job(db, args, ticket, now)
                else:
                    code = execute_job(db, args.job_id, args.program, args.gpu_free_mib, args.gpu_wait)
                sys.exit(code)
            db.execute('BEGIN IMMEDIATE')
            if args.command == 'watch':
                from .watch import watch
                print(watch(db, now, args.stall_min, args.idle_min, args.answer_min,
                            args.subagent_stall_min, args.queue_min))
                return
            if args.command in ('list', 'show', 'brief', 'status'):
                from .jobs import sync_jobs
                sync_jobs(db, now)
            if args.command == 'status':
                from .watch import holder_description, public_state, snapshot
                from .autopilot import active
                state = public_state(snapshot(db, now))
                value = active(db, now)
                state['autopilot'] = {'on': bool(value), 'until': value['until'] if value else None,
                                      'projects': value['projects'] if value else []}
                if args.json:
                    print(json.dumps(state, ensure_ascii=False))
                else:
                    for key, label in [('running', '运行中'), ('queued', '排队中'), ('failed', '失败'),
                                       ('stalled', '卡住'), ('idle', '没人做'),
                                       ('unclaimed', '没人接手')]:
                        print(f'{label} {len(state[key])} 件')
                        for item in state[key]:
                            detail = ''
                            if key == 'queued':
                                holders = '、'.join(holder_description(holder, True)
                                                   for holder in item['held_by'][:4])
                                if len(item['held_by']) > 4:
                                    holders += f" 等 {len(item['held_by'])} 个"
                                detail = f"（等 {item['lock']}"
                                if 'capacity' in item:
                                    detail += f"，{item['capacity']} 个位都占着："
                                    detail += holders + '）'
                                else:
                                    detail += f'，{holders}）' if holders else '）'
                            print(f"  {item['ticket']} {item['title']}{detail}")
                    for check in state['acceptance']:
                        detail = '排队' if check['status'] == 'queued' else '执行中'
                        locks = ','.join(check['locks'])
                        print(f"验收{detail} {check['ticket']} {check['name']} {locks}".rstrip())
                    agents = state['subagents']
                    stalled = sum(item['stalled'] for item in agents)
                    print(f'会话内子代理 {len(agents)} 个（可能卡住 {stalled} 个）')
                return
            if args.command in ('handoff', 'release', 'report', 'done', 'drop', 'edit', 'ask', 'log'):
                check_owner(db, args.id, open_only=args.command != 'edit')
            COMMANDS[args.command](db, args, now)
    except DeskError as exc:
        if str(exc):
            print(str(exc), file=sys.stderr)
        sys.exit(exc.code)
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
