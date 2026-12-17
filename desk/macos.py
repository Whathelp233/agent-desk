"""One-shot launchd jobs. Never install task definitions in a login directory."""
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import time
import uuid

from .model import now_time, stamp
from .store import event, home, session_id


def enabled():
    return bool(os.environ.get('DESK_LAUNCHCTL')) or (
        sys.platform == 'darwin' and not os.environ.get('DESK_SYSTEMD_RUN'))


def label():
    return 'local.agent-desk.job.' + uuid.uuid4().hex


def domain():
    return f'gui/{os.getuid()}'


def control(*args):
    return subprocess.run([os.environ.get('DESK_LAUNCHCTL', '/bin/launchctl'), *args],
                          capture_output=True, text=True, timeout=4)


def state(unit):
    try:
        result = control('print', f'{domain()}/{unit}')
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'
    if result.returncode:
        if result.returncode == 113 or 'Could not find service' in result.stderr:
            return 'inactive'
        return 'unknown'
    # Inspect only the top-level service state. Other fields may include user arguments.
    match = re.search(r'^\s*state = (.+)$', result.stdout, re.M)
    if not match:
        return 'unknown'
    if match[1].strip() in ('exited', 'not running'):
        return 'inactive'
    return 'active'


def bootstrap(unit, argv, workdir, log_dir):
    env = {k: os.environ[k] for k in ('PATH', 'DESK_LOCK_POLL_S', 'DESK_ACCEPT_BIN',
                                     'DESK_NOTIFY_SEND', 'DESK_LAUNCHCTL') if k in os.environ}
    env.update(DESK_HOME=str(home().resolve()), DESK_SESSION_ID=session_id())
    spec = dict(Label=unit, ProgramArguments=argv, WorkingDirectory=workdir,
                RunAtLoad=True, KeepAlive=False, LaunchOnlyOnce=True,
                EnvironmentVariables=env, StandardErrorPath=str(log_dir / 'launcher.log'))
    # Keep arguments out of persistent LaunchAgents and use a private file until loaded.
    with tempfile.TemporaryDirectory(prefix='desk-') as folder:
        path = Path(folder) / (unit + '.plist')
        with path.open('wb') as stream:
            plistlib.dump(spec, stream, fmt=plistlib.FMT_BINARY)
        return control('bootstrap', domain(), str(path))


def start(db, job_id, unit, argv, workdir, log_dir, no_wait):
    # Publish the row only after submission. A fast child waits for the transaction.
    uncertain = False
    try:
        result = bootstrap(unit, argv, workdir, log_dir)
        error = (result.stderr.strip() or f'退出码 {result.returncode}') if result.returncode else ''
    except subprocess.TimeoutExpired:
        uncertain = True
        error = 'launchctl 超时'
    except OSError as exc:
        error = str(exc)
    if error:
        message = f'launchd 启动异常，需检查图形登录会话和 launcher.log。{error}'
        print(message, file=sys.stderr)
        ticket = db.execute('SELECT ticket_id FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
        if not uncertain or state(unit) == 'inactive':
            db.execute('UPDATE jobs SET ended_at=?,exit_code=-1 WHERE id=?',
                       (stamp(now_time()), job_id))
            event(db, now_time(), ticket, 'job-end', message)
        else:
            event(db, now_time(), ticket, 'sync-unknown', str(job_id))
        db.commit()
        return 2
    db.commit()
    if no_wait:
        print(f'{unit} {log_dir}')
        return 0
    unknown = 0
    while True:
        job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if job['ended_at']:
            return job['exit_code'] if job['exit_code'] is not None else 2
        status = state(unit)
        if status == 'inactive':
            # Re-read after probing to avoid overwriting a concurrent successful exit.
            from .jobs import mark_lost
            mark_lost(db, now_time(), job)
            db.commit()
            continue
        unknown = unknown + 1 if status == 'unknown' else 0
        if unknown >= 3:
            print('无法确认 launchd 任务状态，请用 desk jobs 核对后再操作', file=sys.stderr)
            return 2
        time.sleep(.5)
