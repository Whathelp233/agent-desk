#!/usr/bin/env python3
"""预览或安装后台任务巡查定时器。"""
import argparse
import os
from pathlib import Path
import shlex
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    home = Path(os.environ['HOME'])
    desk = Path(os.environ.get('DESK_BIN') or home / '.local/bin/desk').expanduser().resolve()
    directory = home / '.config/systemd/user'
    files = {
        'desk-watch.service': ('[Unit]\nDescription=巡查后台任务\n\n[Service]\nType=oneshot\n'
                               f'ExecStart={shlex.quote(str(desk))} watch\n'
                               'Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus\n'),
        'desk-watch.timer': ('[Unit]\nDescription=定时巡查后台任务\n\n[Timer]\n'
                             'OnBootSec=2min\nOnUnitActiveSec=5min\nPersistent=true\n\n'
                             '[Install]\nWantedBy=timers.target\n'),
    }
    for name, content in files.items():
        path = directory / name
        print(f'{"写入" if args.apply else "预览"} {path}\n{content}')
        if args.apply and (not path.exists() or path.read_text(encoding='utf-8') != content):
            directory.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8')
    systemctl = os.environ.get('DESK_SYSTEMCTL', 'systemctl')
    for command in ([systemctl, '--user', 'daemon-reload'],
                    [systemctl, '--user', 'enable', '--now', 'desk-watch.timer']):
        print(shlex.join(command))
        if args.apply:
            subprocess.run(command, check=True)


if __name__ == '__main__':
    main()
