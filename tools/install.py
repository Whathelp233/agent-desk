#!/usr/bin/env python3
"""Install a per-user launcher without changing login profiles or client permissions."""
import argparse
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desk.launcher import wrapper


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='写入用户级启动脚本，默认只预览')
    parser.add_argument('--watch', action='store_true', help='同时配置定时巡查')
    parser.add_argument('--bin-dir', type=Path, default=Path.home()/'.local/bin')
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error('请使用 Python 3.12 或更高版本运行安装器')
    if sys.platform not in ('darwin', 'linux'):
        parser.error('仅支持 Linux 和 macOS')
    if not shutil.which('git'):
        parser.error('缺少 git，请先安装 Git')
    target = args.bin_dir.expanduser().resolve() / 'desk'
    source = ROOT / 'bin/desk'
    if target == source or target.is_symlink():
        parser.error(f'不会覆盖源码或符号链接 {target}，请另选 --bin-dir')
    text = wrapper()
    print(f'{platform.system()} {platform.machine()} · Python {platform.python_version()}')
    print('写入' if args.apply else '预览', target, '→', source, flush=True)
    if target.exists() and (not target.is_file() or target.read_text() != text):
        parser.error(f'已有其他启动文件 {target}，请选择空的 --bin-dir')
    if args.apply:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not target.exists():
            with target.open('x', encoding='utf-8') as stream:
                stream.write(text)
        target.chmod(0o755)
        subprocess.run([str(target), '--help'], check=True, stdout=subprocess.DEVNULL)
    if args.watch:
        command = [sys.executable, str(ROOT/'tools/install_watch.py')]
        if args.apply:
            command.append('--apply')
        subprocess.run(command, env=dict(os.environ, DESK_BIN=str(target)), check=True)
    if shutil.which('desk') != str(target):
        print('使用完整路径，或在当前终端执行 export PATH=' + shlex.quote(str(target.parent)) + ':$PATH')


if __name__ == '__main__':
    main()
