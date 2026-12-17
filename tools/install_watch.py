#!/usr/bin/env python3
"""预览、安装或卸载用户级后台任务巡查定时器。"""
import argparse
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile


LAUNCHD_LABEL = 'local.agent-desk.watch'


def _desk_path(home, *, search_path=False):
    configured = os.environ.get('DESK_BIN')
    if configured:
        return Path(configured).expanduser().resolve()

    default = (home / '.local/bin/desk').resolve()
    if search_path:
        # Prefer the standard per-user installation, then honor PATH for
        # installs that expose desk elsewhere (including paths with spaces).
        if default.exists():
            return default
        found = shutil.which('desk', path=os.environ.get('PATH', os.defpath))
        if found:
            return Path(found).resolve()
    return default


def _systemd(home, *, apply, uninstall):
    desk = _desk_path(home)
    directory = home / '.config/systemd/user'
    files = {
        'desk-watch.service': ('[Unit]\nDescription=巡查后台任务\n\n[Service]\nType=oneshot\n'
                               f'ExecStart={shlex.quote(str(desk))} watch\n'
                               'Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus\n'),
        'desk-watch.timer': ('[Unit]\nDescription=定时巡查后台任务\n\n[Timer]\n'
                             'OnBootSec=2min\nOnUnitActiveSec=5min\nPersistent=true\n\n'
                             '[Install]\nWantedBy=timers.target\n'),
    }
    systemctl = os.environ.get('DESK_SYSTEMCTL') or 'systemctl'

    if uninstall:
        removable = []
        for name in files:
            path = directory / name
            if path.exists() and path.read_text(encoding='utf-8') == files[name]:
                removable.append(path)
                print(f'{"删除" if apply else "预览删除"} {path}')
            else:
                print(f'保留（内容与本工具生成版本不符或文件不存在） {path}')
        disable = [systemctl, '--user', 'disable', '--now', 'desk-watch.timer']
        reload = [systemctl, '--user', 'daemon-reload']
        print(shlex.join(disable))
        if apply:
            subprocess.run(disable, check=True)
            for path in removable:
                path.unlink()
        print(shlex.join(reload))
        if apply:
            subprocess.run(reload, check=True)
        return

    for name, content in files.items():
        path = directory / name
        print(f'{"写入" if apply else "预览"} {path}\n{content}')
        if apply and (not path.exists() or path.read_text(encoding='utf-8') != content):
            directory.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8')

    for command in ([systemctl, '--user', 'daemon-reload'],
                    [systemctl, '--user', 'enable', '--now', 'desk-watch.timer']):
        print(shlex.join(command))
        if apply:
            subprocess.run(command, check=True)


def _launchd_plist(home):
    desk = _desk_path(home, search_path=True)
    configured_home = os.environ.get('DESK_HOME') or '~/agent-desk/state'
    desk_home = Path(configured_home).expanduser().resolve()
    environment = {
        'DESK_HOME': str(desk_home),
        'HOME': str(home),
        'PATH': os.environ.get('PATH', os.defpath),
    }
    return {
        'Label': LAUNCHD_LABEL,
        'ProgramArguments': [str(desk), 'watch'],
        'StartInterval': 300,
        'RunAtLoad': True,
        'EnvironmentVariables': environment,
    }


def _write_if_changed(path, content):
    if path.exists() and path.read_bytes() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '.',
                                         delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def _launchctl_command(launchctl, *arguments):
    command = [launchctl, *arguments]
    print(shlex.join(command))
    subprocess.run(command, check=True)


def _launchd(home, *, apply, uninstall):
    launchctl = os.environ.get('DESK_LAUNCHCTL') or 'launchctl'
    path = home / 'Library/LaunchAgents' / f'{LAUNCHD_LABEL}.plist'
    domain = f'gui/{os.getuid()}'
    service = f'{domain}/{LAUNCHD_LABEL}'

    if uninstall:
        print(f'{"删除" if apply else "预览删除"} {path}')
        print(shlex.join([launchctl, 'bootout', service]))
        if not apply:
            return
        loaded = subprocess.run([launchctl, 'print', service],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                check=False).returncode == 0
        if loaded:
            _launchctl_command(launchctl, 'bootout', service)
        path.unlink(missing_ok=True)
        return

    content = plistlib.dumps(_launchd_plist(home), sort_keys=True)
    print(f'{"写入" if apply else "预览"} {path}\n{content.decode("utf-8")}', end='')
    print(f'launchctl print {service}（已载入且配置未变时不重复安装）')
    print(shlex.join([launchctl, 'bootstrap', domain, str(path)]))
    if not apply:
        return

    changed = _write_if_changed(path, content)
    loaded = subprocess.run([launchctl, 'print', service],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            check=False).returncode == 0
    if loaded and changed:
        _launchctl_command(launchctl, 'bootout', service)
        loaded = False
    if not loaded:
        _launchctl_command(launchctl, 'bootstrap', domain, str(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--uninstall', action='store_true',
                        help='预览或卸载用户级巡查定时器')
    args = parser.parse_args()
    home = Path(os.environ.get('HOME', str(Path.home()))).expanduser().resolve()

    # Keeping the explicit systemctl override as the platform selector lets
    # the Linux backend be exercised on macOS and preserves its old interface.
    if 'DESK_SYSTEMCTL' in os.environ or sys.platform != 'darwin':
        _systemd(home, apply=args.apply, uninstall=args.uninstall)
    else:
        _launchd(home, apply=args.apply, uninstall=args.uninstall)


if __name__ == '__main__':
    main()
