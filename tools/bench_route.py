"""Synthetic cold metadata load + one query. Excludes interpreter startup."""
import json
from pathlib import Path
import statistics
import sys
import time

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from desk.routing import Catalog


def measure(size):
    items = [dict(id=f't{i}', spaces=['active' if i % 5 == 0 else 'other'],
                  terms=[f'key{i}'], path=str(root / 'README.md')) for i in range(size)]
    raw = json.dumps(dict(version=1, spaces={'active': [str(root)],
                                             'other': [str(root.parent / 'sample-project')]},
                          skills=items))
    samples = []
    for _ in range(4):
        start = time.perf_counter()
        result = Catalog(json.loads(raw)).route(root, 'key5')
        samples.append((time.perf_counter() - start) * 1000)
        if [m['id'] for m in result['matches']] != ['t5']:
            raise RuntimeError('unexpected results')
    return round(statistics.median(samples), 2)


if __name__ == '__main__':
    print(json.dumps({size: measure(size) for size in (100, 1000, 10000)}))
