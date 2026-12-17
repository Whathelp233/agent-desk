#!/usr/bin/env python3
"""Exercise installation and handoff in a temporary home. --jobs uses real user services."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def check_launch_agent(home, run):
    # Use a unique label and the disposable HOME, never an existing watch service.
    label = 'local.agent-desk.smoke.' + uuid.uuid4().hex
    script = ("import install_watch as installer; "
              f"installer.LAUNCHD_LABEL={label!r}; installer.main()")
    def install(*args):
        return run(sys.executable, '-c',
                   f"import sys; sys.path.insert(0, {str(ROOT/'tools')!r}); " + script,
                   '--apply', *args)
    report = home/'data/routing-audit.json'
    if report.exists():
        raise RuntimeError('expected an unused routing audit path')
    try:
        install()
        for _ in range(100):
            if report.exists():
                break
            time.sleep(.1)
        if not report.is_file() or not json.loads(report.read_text())['ok']:
            raise RuntimeError('launchd did not produce the expected routing audit')
        install()
    finally:
        install('--uninstall')
    if (home/'Library/LaunchAgents'/f'{label}.plist').exists():
        raise RuntimeError('smoke LaunchAgent file left behind')
    print('launchd: timer loaded, initial audit passed, reinstall and uninstall passed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jobs', action='store_true')
    parser.add_argument('--timer', action='store_true', help='macOS 临时巡查服务实测')
    args = parser.parse_args()
    if args.timer and sys.platform != 'darwin':
        parser.error('--timer 仅用于 macOS')
    with tempfile.TemporaryDirectory(prefix='desk-smoke-') as tmp:
        home = Path(tmp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith('DESK_')}
        env.update(HOME=str(home), DESK_HOME=str(home/'data'), DESK_SESSION_ID='client-a',
                   DESK_LOG_ROOT=str(home/'logs'), DESK_NOTIFY_SEND=shutil.which('true'),
                   PATH=str(home/'.local/bin') + os.pathsep + env['PATH'])
        (home/'agent-desk').symlink_to(ROOT)
        (home/'data').mkdir()
        shutil.copyfile(ROOT/'docs/routing.example.json',home/'data/routing.json')
        def run(*command, expected=0):
            p = subprocess.run(command, cwd=home, env=env, timeout=60, text=True,
                               capture_output=True)
            if p.returncode != expected:
                for log in (home/'logs').rglob('*.log'):
                    print(log.name, log.read_text(errors='replace')[-1500:], file=sys.stderr)
                raise RuntimeError(f'{command} returned {p.returncode}: {p.stdout} {p.stderr}')
            return p.stdout.strip()

        run(sys.executable, ROOT/'tools/install.py', '--apply')
        run(sys.executable, ROOT/'tools/install_watch.py')
        stats = json.loads(run('desk', 'govern', '--json'))
        if not stats['ok'] or not stats['cases']:
            raise RuntimeError(stats)
        task = run('desk', 'add', 'smoke')
        run('desk', 'claim', task)
        run('desk', 'accept', task, '--name','first', '--test','true')
        if args.jobs:
            run('desk','run',task,'--name','smoke-'+uuid.uuid4().hex[:12],
                '--','desk','accept',task,'--name','second','--test','true')
        env['DESK_SESSION_ID'] = 'client-b'
        run('desk', 'claim', task, expected=3)
        env['DESK_SESSION_ID'] = 'client-a'
        run('desk', 'handoff', task, '--note', 'verify')
        env['DESK_SESSION_ID'] = 'client-b'
        run('desk', 'claim', task)
        run('desk', 'done', task)
        if sys.platform == 'darwin':
            print(run('desk','gpu','--json'))
        if args.timer:
            check_launch_agent(home, run)
        print(f'{sys.platform}: installed, {stats["cases"]} routing cases, '
              f'acceptance, handoff, closure passed. Real background service: {args.jobs}')


if __name__ == '__main__':
    main()
