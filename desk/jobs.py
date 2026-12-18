"""后台任务启动、完成和对账。"""
import fcntl
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from typing import Any

from . import macos
from .model import now_time, parse_time, stamp
from .store import event, home, session_id


def session_env() -> dict[str, str]:
    env = os.environ.copy()
    runtime = Path(env.get('DESK_RUNTIME_ROOT', '/run/user')) / str(os.getuid())
    if (runtime / 'bus').exists():
        env.setdefault('XDG_RUNTIME_DIR', str(runtime))
        env.setdefault('DBUS_SESSION_BUS_ADDRESS', f'unix:path={runtime / "bus"}')
    return env


def service_state(unit: str) -> str:
    if unit and unit.startswith('local.agent-desk.job.'):
        return macos.state(unit)
    try:
        result = subprocess.run(
            [os.environ.get('DESK_SYSTEMCTL', 'systemctl'), '--user', 'show',
             '-p', 'LoadState', '-p', 'ActiveState', unit],
            capture_output=True, text=True, timeout=3, env=session_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return 'unknown'
    states = dict(line.split('=', 1) for line in result.stdout.splitlines()
                  if '=' in line)
    if states.get('LoadState') == 'not-found':
        return 'inactive'
    if states.get('ActiveState') in ('inactive', 'failed'):
        return 'inactive'
    if states.get('ActiveState') in ('active', 'activating', 'deactivating', 'reloading'):
        return 'active'
    return 'unknown'


def record_unknown(db: Any, now: Any, job: Any) -> None:
    last = db.execute(
        "SELECT ts FROM events WHERE ticket_id=? AND kind='sync-unknown' AND text=? "
        'ORDER BY id DESC LIMIT 1', (job['ticket_id'], str(job['id'])),
    ).fetchone()
    if not last or now - parse_time(last['ts']) >= timedelta(hours=1):
        event(db, now, job['ticket_id'], 'sync-unknown', str(job['id']))


def notify(db: Any, now: Any, ticket_id: str | None, message: str,
           title: str | None = None) -> None:
    if title is None:
        ticket = db.execute('SELECT title FROM tickets WHERE id=?', (ticket_id,)).fetchone()
        title = ticket['title']
    try:
        if sys.platform == 'darwin' and not os.environ.get('DESK_NOTIFY_SEND'):
            script = ('on run argv\n display notification (item 2 of argv) '
                      'with title (item 1 of argv)\nend run')
            command = ['/usr/bin/osascript', '-e', script, '--', title, message]
        else:
            command = [os.environ.get('DESK_NOTIFY_SEND', 'notify-send'), title, message]
        result = subprocess.run(command, capture_output=True, text=True, env=session_env(), timeout=5)
        if result.returncode:
            event(db, now, ticket_id, 'notify-failed',
                  f'通知退出码 {result.returncode}：{result.stderr.strip()}')
    except (OSError, subprocess.TimeoutExpired) as exc:
        event(db, now, ticket_id, 'notify-failed', str(exc))


def sync_jobs(db: Any, now: Any, ticket_id: str | None = None) -> int:
    lost = 0
    cutoff = stamp(now - timedelta(hours=24))
    jobs = db.execute(
        'SELECT * FROM jobs WHERE (? IS NULL OR ticket_id=?) AND (ended_at IS NULL OR '
        '(exit_code IS NULL AND ended_at>=? AND ended_at<=?))', (ticket_id,ticket_id,cutoff, stamp(now)),
    ).fetchall()
    for job in jobs:
        state = service_state(job['unit'])
        if state == 'unknown':
            record_unknown(db, now, job)
        elif state == 'active' and job['ended_at']:
            changed = db.execute(
                'UPDATE jobs SET ended_at=NULL WHERE id=? AND ended_at=? AND exit_code IS NULL',
                (job['id'], job['ended_at']),
            )
            if changed.rowcount:
                event(db, now, job['ticket_id'], 'job-found',
                      f"任务 {job['id']} 之前误判为丢失，服务仍在运行")
        elif state == 'inactive' and not job['ended_at']:
            lost += mark_lost(db, now, job)
    return lost


def mark_lost(db, now, job):
    changed = db.execute(
        'UPDATE jobs SET ended_at=?,exit_code=NULL WHERE id=? AND ended_at IS NULL',
        (stamp(now), job['id']),
    )
    if changed.rowcount:
        event(db, now, job['ticket_id'], 'job-lost',
              f"单元已不存在，结果未写回，日志 {job['log_dir']}")
        notify(db, now, job['ticket_id'], f"后台任务异常结束（进程不在了），日志 {job['log_dir']}")
        return 1
    return 0


def job_status(job: Any) -> str:
    if not job['ended_at']:
        return f"排队中（{job['waiting_lock']}）" if job['waiting_lock'] else '运行中'
    if job['exit_code'] is None:
        return '丢失'
    return '成功' if job['exit_code'] == 0 else f"失败 {job['exit_code']}"


def job_line(job: Any, now: Any) -> str:
    end = parse_time(job['ended_at']) if job['ended_at'] else now
    seconds = max(0, int((end - parse_time(job['started_at'])).total_seconds()))
    return (f"{job['id']} {job['ticket_id']} {job['name']} {job_status(job)} "
            f"{job['started_at']} {seconds}秒 {job['log_dir']}")


def start_job(db: Any, args: Any, ticket: Any, now: Any) -> int:
    use_launchd = macos.enabled()
    if use_launchd and args.mem is not None:
        raise ValueError('macOS 不支持 systemd 的 --mem 硬限制，任务未启动')
    if args.lock:
        lock_poll_seconds()
        for spec in args.lock:
            lock_capacity(spec)
    name = re.sub(r'[^A-Za-z0-9_-]', '-', args.name or Path(args.program[0]).name)
    cur = db.execute(
        'INSERT INTO jobs(ticket_id,name,started_at,stall_min,locks,notify_success) '
        'VALUES(?,?,?,?,?,?)',
        (ticket['id'], name, stamp(now), args.stall_min, json.dumps(args.lock), args.notify),
    )
    job_id = cur.lastrowid
    unit = macos.label() if use_launchd else f"desk-{ticket['id'].lower()}-{job_id}-{name}"
    log_dir = Path(os.environ.get('DESK_LOG_ROOT', str(Path.home() / '.local/state/agent-desk/logs')))
    log_dir = log_dir / ticket['project'] / ticket['id'] / f'{job_id}-{name}'
    log_dir = log_dir.resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    db.execute('UPDATE jobs SET unit=?,log_dir=? WHERE id=?', (unit, str(log_dir), job_id))
    event(db, now, ticket['id'], 'run', f'{unit} {shlex.join(args.program)}')
    if getattr(args, 'require_directory', False):
        workdir = ticket['dir']
    else:
        workdir = ticket['dir'] if os.path.isdir(ticket['dir']) else str(log_dir)
    worker = [sys.executable, str(Path(__file__).resolve().parent.parent / 'bin/desk'),
              'job-exec', str(job_id)]
    if args.gpu_free_mib is not None:
        worker += ['--gpu-free-mib', str(args.gpu_free_mib), '--gpu-wait', str(args.gpu_wait)]
    worker += ['--', *args.program]
    if use_launchd:
        return macos.start(db, job_id, unit, worker, workdir, log_dir, args.no_wait)
    db.commit()
    command = [os.environ.get('DESK_SYSTEMD_RUN', 'systemd-run'), '--user', '--unit', unit,
               '--collect']
    if not args.no_wait:
        command.append('--wait')
    command += ['-p', f"MemoryMax={args.mem or '3G'}", f'--working-directory={workdir}',
                '-E', f'DESK_SESSION_ID={session_id()}',
                '-E', f'DESK_HOME={home().resolve()}', '-E', f"PATH={os.environ.get('PATH', '')}"]
    for key in ('DBUS_SESSION_BUS_ADDRESS', 'DISPLAY', 'WAYLAND_DISPLAY', 'DESK_LOCK_POLL_S'):
        if key in os.environ:
            command += ['-E', f'{key}={os.environ[key]}']
    command += ['--', *worker]
    launch_failed = False
    try:
        result = subprocess.run(command)
        code = result.returncode
        reason = f'systemd-run 退出码 {code}'
    except OSError as exc:
        launch_failed = True
        code = 2
        reason = f'systemd-run 启动失败：{exc}'
    job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if code and not job['ended_at']:
        # A running unit can survive a failed or interrupted systemd-run client.
        state = 'inactive' if launch_failed else service_state(unit)
        if state == 'unknown':
            record_unknown(db, now_time(), job)
            db.commit()
        elif state == 'inactive':
            changed = db.execute(
                'UPDATE jobs SET ended_at=?,exit_code=-1 WHERE id=? AND ended_at IS NULL',
                (stamp(now_time()), job_id),
            )
            if changed.rowcount:
                event(db, now_time(), ticket['id'], 'job-end', reason)
                notify(db, now_time(), ticket['id'], f'后台任务启动失败，日志 {log_dir}')
                db.commit()
                return 2
    if args.no_wait and (code == 0 or not job['ended_at']):
        print(f'{unit} {log_dir}')
        return 0
    return code


def lock_poll_seconds() -> float:
    value = os.environ.get('DESK_LOCK_POLL_S', '5')
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f'DESK_LOCK_POLL_S={value} 无效，期望有限正数（秒）')
    return seconds


def read_capacities() -> dict[str, int]:
    path = home() / 'locks/capacity.json'
    expected = ('期望 JSON 对象，键为资源锁名字，值为正整数，'
                '例如 {"sim": 4}')
    try:
        values = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError(f'{path} 无效：{expected}') from exc
    if (not isinstance(values, dict)
            or any(not re.fullmatch(r'[A-Za-z0-9_-]+', name)
                   or type(count) is not int or count <= 0
                   for name, count in values.items())):
        raise ValueError(f'{path} 无效：{expected}')
    return values


def lock_capacity(spec: str) -> int:
    values = read_capacities()
    name, separator, count = spec.partition(':')
    return int(count) if separator else values.get(name, 1)


def set_capacity(name: str, count: int | None) -> None:
    directory = home() / 'locks'
    directory.mkdir(parents=True, exist_ok=True)
    # 串行化读改写；临时文件与目标同目录，rename 保证原子替换。
    with (directory / 'capacity.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        values = read_capacities()
        if count is None:
            values.pop(name, None)
        else:
            values[name] = count
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=directory, delete=False) as temp:
            temp_path = Path(temp.name)
            try:
                json.dump(values, temp, ensure_ascii=False)
                temp.write('\n')
                temp.close()
                temp_path.replace(directory / 'capacity.json')
            finally:
                temp_path.unlink(missing_ok=True)


def lock_is_full(name: str, count: int) -> bool:
    for slot in range(count):
        try:
            handle = (home() / 'locks' / f'{name}.{slot}.lock').open()
        except FileNotFoundError:
            return False
        with handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            return False
    return True


def read_holder(path: Path) -> dict | None:
    try:
        holder = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return None
    # 占用文件是外部输入，残缺或无效的记录不参与展示。
    required = {'pid', 'since', 'job', 'ticket', 'job_name', 'step', 'command'}
    if not isinstance(holder, dict) or not required <= holder.keys():
        return None
    if not isinstance(holder['pid'], int):
        return None
    if holder['pid'] <= 0 or not isinstance(holder['since'], str):
        return None
    try:
        parse_time(holder['since'])
        os.kill(holder['pid'], 0)
    except (ValueError, ProcessLookupError):
        return None
    except PermissionError:
        pass  # 进程存在，但当前用户无权发信号。
    return holder


def lock_holders(name: str) -> list[dict]:
    return [holder for path in sorted((home() / 'locks').glob(f'{name}.*.holder'))
            if (holder := read_holder(path)) is not None]


def acquire_lock(spec: str, job: Any, program: list[str], step: bool,
                 log: Any, stack: ExitStack, poll_s: float) -> None:
    name = spec.split(':')[0]
    directory = home() / 'locks'
    directory.mkdir(parents=True, exist_ok=True)
    log.write(f'等待资源 {name}\n')
    log.flush()
    while True:
        count = lock_capacity(spec)
        for slot in range(count):
            handle = (directory / f'{name}.{slot}.lock').open('a')
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                continue
            stack.enter_context(handle)
            path = directory / f'{name}.{slot}.holder'
            holder = {'pid': os.getpid(), 'since': stamp(now_time()),
                      'job': job['id'] if job else None,
                      'ticket': job['ticket_id'] if job else None,
                      'job_name': job['name'] if job else None, 'step': step,
                      'command': shlex.join(program)[:120]}
            # rename 必须在同目录，读者只会看见完整的 JSON。
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             dir=directory, delete=False) as temp:
                temp_path = Path(temp.name)
                try:
                    json.dump(holder, temp, ensure_ascii=False)
                    temp.close()
                    temp_path.replace(path)
                finally:
                    temp_path.unlink(missing_ok=True)
            # 先删除占用记录，再关闭文件释放 flock，避免删掉下一位的记录。
            stack.callback(path.unlink, missing_ok=True)
            return
        time.sleep(poll_s)


def acquire_locks(db: Any, job: Any, log: Any, stack: ExitStack,
                  program: list[str]) -> None:
    locks = sorted(json.loads(job['locks']), key=lambda item: item.split(':')[0])
    if not locks:
        return
    poll_s = lock_poll_seconds()
    for spec in locks:
        name = spec.split(':')[0]
        db.execute('UPDATE jobs SET waiting_lock=? WHERE id=?', (name, job['id']))
        event(db, now_time(), job['ticket_id'], 'lock-wait', str(job['id']))
        db.commit()
        acquire_lock(spec, job, program, False, log, stack, poll_s)
    db.execute('UPDATE jobs SET waiting_lock=NULL WHERE id=?', (job['id'],))
    event(db, now_time(), job['ticket_id'], 'lock-acquired', str(job['id']))
    db.commit()


def execute_step(db: Any, spec: str, program: list[str]) -> int:
    job = None
    poll_s = lock_poll_seconds()
    name = spec.split(':')[0]
    if db is not None:
        job_id = int(os.environ['DESK_JOB_ID'])
        job = db.execute('SELECT * FROM jobs WHERE id=? AND ended_at IS NULL',
                         (job_id,)).fetchone()
        if not job:
            raise ValueError(f'DESK_JOB_ID={job_id} 找不到运行中的任务')
        held = {item.split(':')[0] for item in json.loads(job['locks'])}
        if held:
            if name not in held:
                raise ValueError(f"任务已持有 {'、'.join(sorted(held))}，单步锁只能在不持锁的"
                                 '任务里用，或把所有锁都写到 desk run --lock 上')
            return run_step(program)
    text = f"{job['id']} {spec} 单步" if job else ''
    if job:
        db.execute('UPDATE jobs SET waiting_lock=? WHERE id=?', (name, job['id']))
        event(db, now_time(), job['ticket_id'], 'lock-wait', text)
        db.commit()
    acquired = False
    try:
        with ExitStack() as stack:
            acquire_lock(spec, job, program, True, sys.stderr, stack, poll_s)
            acquired = True
            if job:
                db.execute('UPDATE jobs SET waiting_lock=NULL WHERE id=?', (job['id'],))
                event(db, now_time(), job['ticket_id'], 'lock-acquired', text)
                db.commit()
            return run_step(program)
    finally:
        if job:
            db.execute('UPDATE jobs SET waiting_lock=NULL WHERE id=?', (job['id'],))
            if acquired:
                event(db, now_time(), job['ticket_id'], 'lock-released', text)
            db.commit()


def run_step(program: list[str]) -> int:
    try:
        return subprocess.run(program).returncode
    except OSError as exc:
        print(f'命令启动失败：{exc}', file=sys.stderr)
        return 127


def execute_job(db: Any, job_id: int, program: list[str], gpu_free_mib=None, gpu_wait=0) -> int:
    from .gpu import wait_for_memory
    from .cli import DeskError, check_owner
    # systemd 重复投递或手动重试时，不能再次执行同一个任务或覆盖其日志。
    db.execute('BEGIN IMMEDIATE')
    job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job:
        raise ValueError(f'找不到任务：{job_id}')
    if job['ended_at'] or db.execute(
            "SELECT 1 FROM events WHERE ticket_id=? AND kind='job-start' AND text=? LIMIT 1",
            (job['ticket_id'], str(job_id))).fetchone():
        raise DeskError('该后台任务已经启动或结束，不能重复执行', 3)
    check_owner(db, job['ticket_id'])
    event(db, now_time(), job['ticket_id'], 'job-start', str(job_id))
    db.commit()
    with (Path(job['log_dir']) / 'out.log').open('w', encoding='utf-8') as log:
        with ExitStack() as stack:
            acquire_locks(db, job, log, stack, program)
            try:
                wait_for_memory(gpu_free_mib, gpu_wait, log)
                env = dict(os.environ, DESK_JOB_ID=str(job_id))
                code = subprocess.run(program, stdout=log, stderr=subprocess.STDOUT,
                                      env=env).returncode
            except (OSError, ValueError) as exc:
                code = 127 if isinstance(exc, OSError) else 2
                log.write(f'命令启动失败：{exc}\n')
                event(db, now_time(), job['ticket_id'], 'job-start-failed', str(exc))
    now = now_time()
    seconds = max(0, int((now - parse_time(job['started_at'])).total_seconds()))
    db.execute('UPDATE jobs SET ended_at=?,exit_code=? WHERE id=?', (stamp(now), code, job_id))
    event(db, now, job['ticket_id'], 'job-end', f'退出码 {code}，耗时 {seconds}秒')
    db.commit()
    if code != 0 or job['notify_success']:
        outcome = '成功' if code == 0 else f'失败（退出码 {code}）'
        notify(db, now, job['ticket_id'], f"后台任务{outcome}，耗时 {seconds}秒")
        db.commit()
    return code
