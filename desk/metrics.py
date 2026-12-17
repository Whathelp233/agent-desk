"""验收时间按区间并集统计，重试按工单与验收项分组。"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import math


def _seconds(duration):
    # 从整数微秒直接四舍五入，避免 1.2345 被浮点表示成略小的数。
    return ((duration // timedelta(microseconds=1) + 500) // 1000) / 1000


def summarize_spans(rows):
    events = []
    work = timedelta()
    ignored = 0
    for row in rows:
        try:
            end = datetime.fromisoformat(row['ended_at'])
            seconds = row['wall_seconds']
            if (end.tzinfo is None or type(seconds) not in (float, int)
                    or not math.isfinite(seconds) or seconds <= 0):
                raise ValueError
            end = end.astimezone(timezone.utc)
            length = timedelta(seconds=seconds)
            start = end - length
        except (KeyError, ValueError, TypeError, OverflowError):
            ignored += 1
            continue
        if length:
            events.extend([(start, 1), (end, -1)])
            work += length
    active = peak = 0
    busy = timedelta()
    previous = None
    # 同一时刻先减后加，相邻的半开区间不会构成并发。
    for instant, change in sorted(events):
        if active:
            busy += instant - previous
        active += change
        peak = max(peak, active)
        previous = instant
    return dict(busy_seconds=_seconds(busy), work_seconds=_seconds(work),
                peak=peak, ignored=ignored)


def summarize_retries(rows):
    groups = defaultdict(list)
    for row in rows:
        if (row.get('ended_at') and row.get('ticket_id') and row.get('name')
                and row['status'] in ('pass', 'fail', 'partial', 'error', 'interrupted')):
            groups[row['name'], row['ticket_id']].append((row['id'], row['status'] == 'pass'))
    results = {}
    for (name, _), attempts in sorted(groups.items()):
        stats = results.setdefault(name, dict(name=name, groups=0, attempts=0, first_pass=0,
                                              recovered=0, regressed=0, unresolved=0))
        passed = [ok for _, ok in sorted(attempts)]
        stats['groups'] += 1
        stats['attempts'] += len(passed)
        stats['first_pass'] += passed[0]
        stats['recovered'] += not passed[0] and passed[-1]
        stats['regressed'] += any(passed) and not passed[-1]
        stats['unresolved'] += not passed[-1]
    return list(results.values())
