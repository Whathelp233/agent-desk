"""同步执行显式验收命令，资源等待和子进程运行期间不持有数据库写锁。"""
import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from . import workflow
from .gpu import wait_for_memory
from .jobs import acquire_lock, lock_poll_seconds
from .metrics import summarize_retries, summarize_spans
from .model import now_time, stamp
from .store import event, home


def runner_command(args, folder):
    executable = os.environ.get('DESK_ACCEPT_BIN') or shutil.which('codex-accept')
    bundled = Path(__file__).resolve().parents[1] / 'bin/codex-accept'
    program = [executable] if executable else [sys.executable, str(bundled)]
    program += ['--report-dir', str(folder), '--ticket', args.id, '--timeout', str(args.timeout)]
    if args.timeout <= 0 or not (args.build or args.test):
        raise ValueError('需要 --build 或 --test，超时秒数须为正整数')
    for kind in ('build', 'test', 'pending'):
        for value in getattr(args, kind):
            if kind != 'pending' and not shlex.split(value):
                raise ValueError('验收命令不能为空')
            program.append(f'--{kind}={value}')
    return program


def verify(path, args, code):
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {0: 'pass', 1: 'fail', 3: 'partial'}.get(code)
    if (not isinstance(data, dict) or not expected or data.get('schema_version') != 1
            or data.get('ticket') != args.id or data.get('status') != expected
            or not data.get('ended_at') or data.get('cwd') != str(Path.cwd())):
        raise ValueError(f'报告与本次工单、工作目录或退出码不一致（{code}）')
    if expected == 'fail' and args.command == 'dispatch':
        checks = data.get('checks')
        if (not isinstance(checks, list) or len(checks) != len(args.test)
                or any(not isinstance(item, dict) or item.get('stage') != 'test'
                       or item.get('argv') != shlex.split(cmd)
                       or item.get('status') not in ('pass', 'fail')
                       for item, cmd in zip(checks, args.test))
                or not any(item['status'] == 'fail' for item in checks)):
            raise ValueError('验收未提供完整的测试失败证据，停止自动升级')
    if expected == 'pass':
        actual = data.get('checks')
        commands = [(kind, shlex.split(cmd)) for kind in ('build', 'test')
                    for cmd in getattr(args, kind)]
        if (not args.test or args.pending or data.get('pending') != []
                or not isinstance(actual, list) or len(actual) != len(commands)):
            raise ValueError('通过报告缺少测试或仍有待验项')
        for item, (kind, argv) in zip(actual, commands):
            if (not isinstance(item, dict) or item.get('stage') != kind or item.get('argv') != argv
                    or item.get('status') != 'pass' or item.get('exit_code') != 0):
                raise ValueError('通过报告没有覆盖全部指定命令')
    return expected


def reserve(db, args, path, locks):
    """同一验收项的独占锁已获得，旧的未结束记录来自异常退出。"""
    from .cli import check_owner
    db.execute('BEGIN IMMEDIATE')
    now = now_time()
    check_owner(db, args.id)
    workflow.guard(db, args.id, final=True)
    key = (args.id, args.name)
    db.execute("UPDATE acceptance_runs SET status='interrupted', ended_at=? "
               'WHERE ticket_id=? AND name=? AND ended_at IS NULL', (stamp(now), *key))
    if args.command == 'dispatch':
        from .dispatch import prepare
        prepare(db, args, now)
    db.execute('INSERT OR IGNORE INTO required_checks(ticket_id,name) VALUES(?,?)', key)
    db.execute("UPDATE tickets SET report_state=NULL WHERE id=? AND report_state='ready'",
               (args.id,))
    row = db.execute("INSERT INTO acceptance_runs(ticket_id,name,status,submitted_at,locks,report) "
                     "VALUES(?,?,'queued',?,?,?)", (*key, stamp(now), json.dumps(locks), str(path)))
    event(db, now, args.id, 'check-start', f'#{row.lastrowid} {args.name}')
    db.commit()
    return row.lastrowid


def accept(db, args):
    from .cli import DeskError, require_ticket
    require_ticket(db, args.id, True)
    if len(set(args.lock)) != len(args.lock):
        raise ValueError('资源锁名字不能重复')
    if args.lock and os.environ.get('DESK_JOB_ID'):
        raise ValueError('在后台任务里请把资源锁统一交给 desk run --lock')
    locks = sorted(args.lock)
    base = home().resolve() / 'acceptance'
    base.mkdir(mode=0o700, exist_ok=True)
    path = base / uuid.uuid4().hex / 'report.json'
    program = runner_command(args, path.parent)
    with (base / f'{args.id}-{args.name}.lock').open('a') as gate:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DeskError('同一验收项正在执行或排队', 3)
        run_id = reserve(db, args, path, locks)
        queued = time.monotonic()
        started = None
        status, code = 'error', 2
        try:
            with ExitStack() as stack:
                owner = dict(id=None, ticket_id=args.id, name=args.name)
                for spec in locks:
                    acquire_lock(spec, owner, ['desk', 'accept', args.id, args.name],
                                 True, sys.stderr, stack, lock_poll_seconds())
                wait_for_memory(args.gpu_free_mib, args.gpu_wait)
                started = time.monotonic()
                db.execute("UPDATE acceptance_runs SET status='running',queue_seconds=? WHERE id=?",
                           (round(started - queued, 3), run_id))
                db.commit()
                if args.command == 'dispatch':
                    from .dispatch import work
                    work(args)
                result = subprocess.run(program)
                status = verify(path, args, result.returncode)
                code = result.returncode
        except KeyboardInterrupt:
            status, code = 'interrupted', 130
        except (OSError, ValueError) as exc:
            print(f'验收执行或报告校验失败：{exc}', file=sys.stderr)
        finally:
            end = time.monotonic()
            now = now_time()
            db.execute('UPDATE acceptance_runs SET status=?,ended_at=?,queue_seconds=?,'
                       'wall_seconds=? WHERE id=?',
                       (status, stamp(now), round((started or end)-queued, 3),
                        round(end-started, 3) if started else None, run_id))
            event(db, now, args.id, 'check-end', f'#{run_id} {args.name} {status}')
            db.commit()
        print(f'{args.id} #{run_id} {args.name} {status}')
        return code


def checks(db, args):
    from .cli import require_ticket
    if args.id:
        require_ticket(db, args.id)
    rows = [dict(row) for row in db.execute("""
        SELECT r.*,t.project FROM acceptance_runs r JOIN tickets t ON t.id=r.ticket_id
        WHERE (? IS NULL OR ticket_id=?) AND (? IS NULL OR t.project=?) ORDER BY r.id
        """, (args.id, args.id, args.project, args.project))]
    first = {}
    for row in rows:
        row['locks'] = json.loads(row['locks'])
        if row['ended_at']:
            first.setdefault((row['ticket_id'], row['name']), row['status'])
    passed = sum(status == 'pass' for status in first.values())
    stats = dict(attempts=len(rows), statuses=Counter(r['status'] for r in rows),
                 first_pass=passed, groups=len(first),
                 first_pass_rate=round(passed / len(first), 4) if first else None,
                 queue_seconds=round(sum(r['queue_seconds'] or 0 for r in rows), 3),
                 wall_seconds=round(sum(r['wall_seconds'] or 0 for r in rows), 3))
    stats['spans'] = summarize_spans([r for r in rows if r['ended_at']])
    stats['by_name'] = summarize_retries(rows)
    if args.json:
        print(json.dumps(dict(summary=stats, runs=rows), ensure_ascii=False))
        return
    print(f"验收 {len(rows)} 次，首次通过 {passed}/{len(first)}，"
          f"累计排队 {stats['queue_seconds']} 秒，累计执行 {stats['wall_seconds']} 秒")
    spans = stats['spans']
    print(f"去重执行 {spans['busy_seconds']} 秒，峰值并发 {spans['peak']}，"
          f"无有效计时 {spans['ignored']} 次")
    for item in stats['by_name']:
        print(f"{item['name']}：首次通过 {item['first_pass']}/{item['groups']}，"
              f"重试通过 {item['recovered']}，回归 {item['regressed']}，未通过 {item['unresolved']}")
    for row in reversed(rows):
        print(f"#{row['id']} {row['ticket_id']} {row['name']} {row['status']} {row['report']}")
