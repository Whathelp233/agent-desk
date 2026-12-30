"""Run SessionStart against synthetic tickets. No model, network or user database."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def measure(root):
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp).resolve() / 'demo'
        cwd.mkdir()
        env = dict(os.environ, DESK_HOME=str(cwd.parent / 'state'),
                   DESK_NOW='2026-01-01T10:00:00+00:00')
        for key in ('DESK_WORKER', 'DESK_STARTUP', 'CLAUDE_ENV_FILE', 'DESK_JOB_ID'):
            env.pop(key, None)

        def desk(*args, **extra):
            return subprocess.run(
                [sys.executable, str(root / 'bin' / 'desk'), *args],
                cwd=cwd, env={**env, **extra}, input=json.dumps({'cwd': str(cwd)}),
                check=True, text=True, capture_output=True, timeout=15,
            ).stdout.strip()

        def sample(**extra):
            response = json.loads(desk('hook', 'session-start', **extra) or '{}')
            context = response.get('hookSpecificOutput', {}).get('additionalContext', '')
            message = response.get('systemMessage', '')
            return dict(context_chars=len(context), banner_chars=len(message),
                        other_project='external-' in context + message,
                        ticket_content='合成样例' in context + message)

        def seed(project):
            ident = desk('add', '合成样例：统计离线测试中缺失的记录并核对导出文件',
                         '--project', project)
            desk('ask', ident, '保留重复行还是按事件标识进行去重？',
                 '--rec', '按事件标识去重，并保留首次出现的记录')

        desk('project', 'add', 'demo', str(cwd))
        results = {'empty': sample()}
        seed('external-a')
        results['other_only'] = sample()
        seed('external-b')
        for _ in range(3):
            seed('demo')
        results['mixed'] = sample()
        results['project_notice'] = sample(DESK_STARTUP='project')
        results['worker'] = sample(DESK_WORKER='1')
        results['worker_with_notice'] = sample(DESK_WORKER='1', DESK_STARTUP='project')
        if '合成样例' not in desk('brief'):
            raise RuntimeError('manual brief unavailable')
        return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, help='trusted local checkout to compare')
    args = parser.parse_args()
    report = {}
    if args.baseline:
        report['before'] = measure(args.baseline.resolve())
    report['current'] = measure(Path(__file__).resolve().parents[1])
    print(json.dumps(report, indent=2))
