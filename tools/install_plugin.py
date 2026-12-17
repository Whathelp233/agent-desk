#!/usr/bin/env python3
"""预览或安装 desk 插件及 Codex 用户级 hook。"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MARKET = ROOT / 'market'


def merge_hooks(path, desk):
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'hooks': {}}
    hooks = data.setdefault('hooks', {})
    command = shlex.quote(str(desk))
    entries = {
        'PreToolUse': {'matcher': 'Bash', 'hooks': [
            {'type': 'command', 'command': f'{command} hook pre-bash', 'timeout': 10}]},
        'SessionStart': {'hooks': [
            {'type': 'command', 'command': f'{command} hook session-start', 'timeout': 10}]},
    }
    changed = False
    for event, entry in entries.items():
        items = hooks.setdefault(event, [])
        if entry not in items:
            items.append(entry)
            changed = True
    if changed or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
            backup = path.with_name(f'{path.name}.bak-{stamp}')
            suffix = 1
            while backup.exists():
                backup = path.with_name(f'{path.name}.bak-{stamp}-{suffix}')
                suffix += 1
            shutil.copy2(path, backup)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n',
                        encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--claude', action='store_true')
    parser.add_argument('--codex', action='store_true')
    args = parser.parse_args()
    use_claude = args.claude or not (args.claude or args.codex)
    use_codex = args.codex or not (args.claude or args.codex)
    steps = []
    if use_claude:
        claude = os.environ.get('CLAUDE_BIN', 'claude')
        steps.extend([
            [claude, 'plugin', 'validate', str(MARKET / 'plugins/desk')],
            [claude, 'plugin', 'marketplace', 'add', str(MARKET), '--scope', 'user'],
            [claude, 'plugin', 'install', 'desk@agent-desk', '--scope', 'user'],
            [claude, 'plugin', 'install', 'desk-ui@agent-desk', '--scope', 'user'],
        ])
    if use_codex:
        codex = os.environ.get('CODEX_BIN', 'codex')
        steps.extend([[codex, 'plugin', 'marketplace', 'add', str(MARKET)],
                      [codex, 'plugin', 'add', 'desk@agent-desk']])
    results = []
    failed = False
    for step in steps:
        label = shlex.join(step)
        if not args.apply:
            results.append((label, '预览'))
            continue
        try:
            proc = subprocess.run(step, capture_output=True, text=True, encoding='utf-8')
            if proc.stdout:
                print(proc.stdout, end='')
            if proc.returncode:
                if proc.stderr:
                    print(proc.stderr, end='', file=sys.stderr)
                results.append((label, f'失败（退出码 {proc.returncode}）'))
                failed = True
                break
        except OSError as exc:
            print(str(exc), file=sys.stderr)
            results.append((label, '失败'))
            failed = True
            break
        results.append((label, '成功'))
    if use_codex and not failed:
        path = Path(os.environ['HOME']) / '.codex' / 'hooks.json'
        desk = Path(os.environ.get('DESK_BIN') or Path(os.environ['HOME']) / '.local/bin/desk').expanduser().resolve()
        label = f'合并 Codex hook 到 {path}'
        if args.apply:
            try:
                merge_hooks(path, desk)
                results.append((label, '成功'))
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                print(str(exc), file=sys.stderr)
                results.append((label, '失败'))
                failed = True
        else:
            results.append((label, '预览'))
        if not failed:
            print('Codex 需要你在交互界面里信任这些 hook 一次。')
    for label, status in results:
        print(f'{status}: {label}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
