"""生成简短的开场简报。"""
import json
import unicodedata
from datetime import datetime
from typing import Any
from .model import parse_time, registered_project, resolve_project, stamp
from .store import setting, ticket_info

ORDER = {'ask': 0, 'answered': 1, 'review': 2, 'blocked': 3}


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in 'WF' else 1 for char in text)


def truncate(text: str) -> str:
    if width(text) <= 100:
        return text
    result = ''
    for char in text:
        if width(result + char) > 99:
            break
        result += char
    return result + '…'


def ticket_line(info: dict[str, Any], now: datetime,
                unclaimed: dict[str, int] | None = None) -> str:
    ticket, question, status = info['ticket'], info['question'], info['stage']
    if status == 'ask':
        minutes = max(0, int((now - parse_time(question['asked_at'])).total_seconds() // 60))
        if minutes < 60:
            elapsed = f'{minutes} 分钟'
        elif minutes < 1440:
            elapsed = f'{minutes // 60} 小时'
        else:
            elapsed = f'{minutes // 1440} 天'
        return (f"? {ticket['id']} {ticket['title']}：{question['text']}"
                f"（推荐：{question['rec']}）· 等 {elapsed}")
    if status == 'answered':
        line = f"→ {ticket['id']} {ticket['title']}：已答「{info['answered']['answer']}」，待处理"
        if unclaimed and ticket['id'] in unclaimed:
            line += f" · {unclaimed[ticket['id']]} 分钟没人接手"
        return line
    symbol = '✓' if status == 'review' else '!'
    note = f" · {ticket['report_note']}" if ticket['report_note'] else ''
    return f"{symbol} {ticket['id']} {ticket['title']}{note}"


def project_notice(db: Any, cwd: str, now: datetime) -> str:
    """按已登记的路径隔离。忽略全局 focus、同名目录和用户填写的正文。"""
    project = registered_project(cwd, db.execute('SELECT * FROM projects'))
    if not project:
        return ''
    park = db.execute('SELECT until FROM parks WHERE project=?', (project,)).fetchone()
    if park and parse_time(park[0]) > now:
        return ''
    rows = db.execute('SELECT * FROM tickets WHERE ended_at IS NULL AND project=?', (project,))
    count = sum(ticket_info(db, row, now)['stage'] in ORDER for row in rows)
    return f'Desk · 当前项目有 {count} 项待处理' if count else ''


def current_project(db: Any, cwd: str, now: datetime) -> str:
    projects = db.execute('SELECT * FROM projects').fetchall()
    current = resolve_project(cwd, projects)
    focus_value = setting(db, 'focus')
    if focus_value:
        focus = json.loads(focus_value)
        if not focus['until'] or parse_time(focus['until']) > now:
            current = focus['project']
    return current


def generate(db: Any, cwd: str, now: datetime) -> str:
    current = current_project(db, cwd, now)
    parks = [row for row in db.execute('SELECT * FROM parks') if parse_time(row['until']) > now]
    parked = {row['project'] for row in parks}
    rows = db.execute('SELECT * FROM tickets WHERE ended_at IS NULL').fetchall()
    entries = [ticket_info(db, row, now) for row in rows]
    entries = [item for item in entries
               if item['stage'] in ORDER and item['ticket']['project'] not in parked]

    def start(item: dict[str, Any]) -> str:
        if item['stage'] == 'ask':
            return item['question']['asked_at']
        if item['stage'] == 'answered':
            return item['answered']['answered_at']
        return item['ticket']['report_at']

    own = sorted((item for item in entries if item['ticket']['project'] == current),
                 key=lambda item: (ORDER[item['stage']], start(item)))
    others: dict[str, list[Any]] = {}
    for item in entries:
        project = item['ticket']['project']
        if project != current:
            others.setdefault(project, []).append(item)
    from .watch import snapshot
    state = snapshot(db, now)
    unclaimed = {item['ticket']: item['minutes'] for item in state['unclaimed']}
    projects = {row['id']: row['project'] for row in rows}
    alerts: dict[str, list[tuple[str, str]]] = {}
    for key in ('failed', 'stalled', 'idle'):
        for item in state[key]:
            project = projects[item['ticket']]
            if project in parked:
                continue
            if key == 'failed':
                detail = ('后台任务丢失' if item['exit_code'] is None else
                          f"后台任务失败（退出码 {item['exit_code']}）")
                symbol = '✗'
            elif key == 'stalled':
                detail = f"后台任务 {item['minutes']} 分钟没有新输出"
                symbol = '⚠'
            else:
                detail = f"标着在做，但 {item['minutes']} 分钟没有动静"
                symbol = '!'
            alerts.setdefault(project, []).append(
                (key, f"{symbol} {item['ticket']} {item['title']}：{detail}"))
    active_jobs = db.execute('SELECT count(*) FROM jobs WHERE ended_at IS NULL').fetchone()[0]
    last = setting(db, 'last_brief_at')
    finished, success = db.execute(
        'SELECT count(*), count(CASE WHEN exit_code=0 THEN 1 END) FROM jobs '
        'WHERE ended_at IS NOT NULL AND ended_at > ?',
        (last or stamp(datetime.min.replace(tzinfo=now.tzinfo)),),
    ).fetchone()
    from .autopilot import active
    autopilot = active(db, now)
    report_value = setting(db, 'autopilot_report')
    report = json.loads(report_value) if report_value else None
    if report and not 0 <= (now - parse_time(report['at'])).total_seconds() < 86400:
        report = None
    if (not entries and not alerts and not active_jobs and not finished
            and not autopilot and not report):
        return ''
    local = now.astimezone()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    reminder = ''
    if local.weekday() == 0 and (not last or parse_time(last) < midnight) and parks:
        reminder = '搁置中：' + ', '.join(
            f"{row['project']}（到 {parse_time(row['until']).astimezone():%m-%d}）"
            for row in parks
        )
    lines = [f'── desk · {current} 等你的 {len(own) + len(alerts.get(current, []))} 件 ──']
    if autopilot:
        projects_text = '、'.join(autopilot['projects']) or '全部'
        lines.append(f"自动档开到 {parse_time(autopilot['until']).astimezone():%H:%M}"
                     f'（覆盖：{projects_text}）')
    if report:
        lines.append(f"夜间报告：{report['path']}（自动决定 {report['auto']} 件待确认，"
                     f"卡住 {report['stuck']} 件）")
    content = [(line, 1, False) for _, line in alerts.get(current, [])]
    content += [(ticket_line(item, now, unclaimed), 1, False) for item in own]
    for project in alerts:
        if project != current:
            others.setdefault(project, [])
    ordered_others = sorted(others.items(), key=lambda pair: min(
        (start(item) for item in pair[1]), default=''))
    for project, items in ordered_others:
        counts = [
            f"{sum(item['stage'] == key for item in items)} {label}"
            for key, label in [('ask', '问'), ('answered', '已答'),
                               ('review', '验收'), ('blocked', '受阻')]
            if any(item['stage'] == key for item in items)
        ]
        for key, label in [('failed', '失败'), ('stalled', '卡住'), ('idle', '没人做')]:
            count = sum(kind == key for kind, _ in alerts.get(project, []))
            if count:
                counts.append(f'{count} {label}')
        total = len(items) + len(alerts.get(project, []))
        content.append((f'{project} {total} 件（{" ".join(counts)}）', total, True))
    available = 8 - 2 - bool(reminder) - bool(autopilot) - bool(report)
    full_len = len(content) + bool(others)
    if full_len <= available:
        shown = content
        hidden = 0
    else:
        shown = []
        used = 0
        for item in content:
            extra = 1 + (1 if item[2] and not any(x[2] for x in shown) else 0)
            if used + extra > available - 1:
                break
            shown.append(item)
            used += extra
        hidden = sum(item[1] for item in content[len(shown):])
    other_heading = False
    for line, _, other in shown:
        if other and not other_heading:
            lines.append('── 其他项目 ──')
            other_heading = True
        lines.append(line)
    if hidden:
        lines.append(f'还有 {hidden} 件 · desk list')
    if reminder:
        lines.append(reminder)
    lines.append(f'执行中 {active_jobs}'
                 + (f' · 新结束 {finished} 个（成功 {success}，失败 {finished - success}）' if finished else '') + ' · 详情 desk list')
    return '\n'.join(truncate(line) for line in lines)


def brief(db: Any, cwd: str, now: datetime) -> str:
    result = generate(db, cwd, now)
    db.execute("INSERT OR REPLACE INTO kv(key,value) VALUES('last_brief_at',?)", (stamp(now),))
    return result
