"""Measure Desk acceptance throughput on the same four offline test files."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shlex
from statistics import median
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SUITES = ('test_workflow.py', 'test_store_cli.py', 'test_history.py', 'test_mcp.py')


def trial(directory, workers):
    env = dict(os.environ, DESK_HOME=directory)
    env.pop('DESK_JOB_ID', None)

    def desk(*args):
        p = subprocess.run([sys.executable, 'bin/desk', *args], env=env, cwd=ROOT,
                           capture_output=True, text=True, timeout=180)
        if p.returncode:
            raise RuntimeError(f'{args}: {p.stdout} {p.stderr}')
        return p.stdout.strip()

    parent = desk('add', '验收吞吐量对照')
    tickets = {name: desk('add', name, '--parent', parent, '--check', 'unit') for name in SUITES}

    def run(name):
        cmd = shlex.join([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', name])
        desk('accept', tickets[name], '--name', 'unit', '--test', cmd)

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(run, SUITES))
    elapsed = time.monotonic()-start
    result = json.loads(desk('checks', '--json'))
    counts = {}
    for row in result['runs']:
        path = Path(row['report'])
        report = json.loads(path.read_text())
        log = (path.parent / report['checks'][0]['log']).read_text()
        match = re.search(r'^Ran (\d+) tests? in', log, re.MULTILINE)
        if not match or not int(match[1]) or row['status'] != 'pass':
            raise RuntimeError(f'验收数量或状态不符：{log[-500:]}')
        name = report['checks'][0]['argv'][-1]
        counts[name] = int(match[1])
    if set(counts) != set(SUITES):
        raise RuntimeError('未覆盖全部测试文件')
    for ident in tickets.values():
        desk('done', ident)
    desk('done', parent)
    return dict(workers=workers, seconds=round(elapsed, 3), counts=counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds', type=int, default=3)
    n = parser.parse_args().rounds
    if n < 1:
        parser.error('rounds must be positive')
    rows = []
    for i in range(n):
        for workers in ((1, 2, 4) if i % 2 == 0 else (4, 2, 1)):
            with tempfile.TemporaryDirectory() as folder:
                row = trial(folder, workers)
            if rows and rows[0]['counts'] != row['counts']:
                raise RuntimeError('各轮测试数不同，不能直接比较')
            rows.append(row)
            print(f"{workers} workers: {row['seconds']}s", file=sys.stderr, flush=True)
    times = {w: median(r['seconds'] for r in rows if r['workers'] == w) for w in (1, 2, 4)}
    print(json.dumps(dict(trials=rows, median_seconds=times,
                          speedup={w: round(times[1]/t, 2) for w, t in times.items()}), indent=2))


if __name__ == '__main__':
    main()
