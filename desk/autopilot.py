"""夜间自动档、续推和报告。"""
import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .activity import session_activity
from .model import parse_time, resolve_project, stamp
from .store import event, setting, ticket_info

STOP_WORDS = ('上车', '动车', '车上', '实车', '推送', 'push', '合并请求', 'merge request',
              '发布', '删除', '覆盖', '清空', 'CLAUDE.md', 'EXECUTOR', '判定规则',
              'holdout', '留出集', '沙箱', 'danger-full-access', '联网')
PROGRESS = ('report', 'log', 'done', 'drop', 'answer', 'ask', 'run', 'claim', 'job-end',
            'auto-progress')


def config(db: Any) -> dict | None:
    value = setting(db, 'autopilot')
    return json.loads(value) if value else None


def active(db: Any, now: datetime) -> dict | None:
    value = config(db)
    return value if value and parse_time(value['until']) > now else None


def covered(value: dict, project: str) -> bool:
    return not value['projects'] or project in value['projects']


def until_time(value: str | None, now: datetime) -> datetime:
    local = now.astimezone()
    if value is None:
        return (local + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    if re.fullmatch(r'\d{2}:\d{2}', value):
        hour, minute = map(int, value.split(':'))
        target = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return target + timedelta(days=1) if target <= local else target
    target = datetime.fromisoformat(value)
    return target.astimezone() if target.tzinfo is None else target


def hard_stop(text: str, rec: str, options: list, stops: list) -> str | None:
    if stops:
        return '、'.join(stops)
    combined = ' '.join([text, rec, *options]).casefold()
    return next((word for word in STOP_WORDS if word.casefold() in combined), None)


def summary(db: Any, value: dict, now: datetime) -> dict:
    start = value['started_at']
    projects = value['projects']
    questions = db.execute(
        'SELECT q.*,t.title,t.project FROM questions q JOIN tickets t ON t.id=q.ticket_id '
        'WHERE q.auto=1 AND q.asked_at>=? AND q.asked_at<=? ORDER BY q.id',
        (start, stamp(now))).fetchall()
    tickets = db.execute('SELECT * FROM tickets').fetchall()
    questions = [q for q in questions if not projects or q['project'] in projects]
    tickets = [t for t in tickets if not projects or t['project'] in projects]
    done = [t for t in tickets if t['end_kind'] == 'done' and t['ended_at']
            and start <= t['ended_at'] <= stamp(now)]
    blocked = [t for t in tickets if not t['ended_at'] and t['report_state'] == 'blocked'
               and t['report_at'] and start <= t['report_at'] <= stamp(now)
               and ticket_info(db, t, now)['stage'] == 'blocked']
    pending = [ticket_info(db, t, now) for t in tickets if not t['ended_at']]
    pending = [i for i in pending if i['stage'] == 'ask' and db.execute(
        "SELECT 1 FROM events WHERE ticket_id=? AND kind='auto-hard-stop' AND ts>=? "
        'AND text=? LIMIT 1', (i['ticket']['id'], start, str(i['question']['id']))).fetchone()]
    stuck = db.execute("SELECT DISTINCT ticket_id FROM events WHERE kind='auto-stuck' "
                       'AND ts>=? AND ts<=?', (start, stamp(now))).fetchall()
    return {'questions': questions, 'done': done, 'blocked': blocked, 'pending': pending,
            'stuck': {row['ticket_id'] for row in stuck}}


def make_report(db: Any, value: dict, now: datetime) -> str:
    data = summary(db, value, now)
    lines = ['# 夜间自动档报告', '', f"时间范围：{value['started_at']} 至 {stamp(now)}",
             '', '## 自动决定的问题']
    for q in data['questions']:
        lines.append(f"- {q['ticket_id']} {q['title']}：{q['text']}；采用：{q['rec']}；"
                     f"时间：{q['asked_at']}")
    if not data['questions']:
        lines.append('无')
    lines += ['', '## 本次完成的工单']
    lines += [f"- {t['id']} {t['title']}" for t in data['done']] or ['无']
    lines += ['', '## 受阻的工单']
    for t in data['blocked']:
        logs = [r['log_dir'] for r in db.execute(
            'SELECT log_dir FROM jobs WHERE ticket_id=? AND log_dir IS NOT NULL', (t['id'],))]
        mark = 'auto-stuck' if t['id'] in data['stuck'] else '无自动卡住标记'
        lines.append(f"- {t['id']} {t['title']}：{t['report_note']}；日志目录："
                     f"{', '.join(logs) or '无'}；{mark}")
    if not data['blocked']:
        lines.append('无')
    lines += ['', '## 等用户回答的问题']
    lines += [f"- {i['ticket']['id']} {i['ticket']['title']}：{i['question']['text']}"
              f"（推荐：{i['question']['rec']}）" for i in data['pending']] or ['无']
    directory = Path(os.environ.get('DESK_LOG_ROOT', str(Path.home() / '.local/state/agent-desk/logs'))) / 'reports'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'autopilot-{now.astimezone():%Y-%m-%d-%H%M}.md'
    base = path
    suffix = 2
    while path.exists():
        path = base.with_name(f'{base.stem}-{suffix}{base.suffix}')
        suffix += 1
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    metadata = {'path': str(path), 'at': stamp(now), 'auto': len(data['questions']),
                'stuck': len(data['stuck'])}
    db.execute("INSERT OR REPLACE INTO kv VALUES('autopilot_report',?)",
               (json.dumps(metadata, ensure_ascii=False),))
    db.execute("DELETE FROM kv WHERE key='autopilot'")
    message = (f"完成 {len(data['done'])}，受阻 {len(data['blocked'])}，"
               f"自动决定 {len(data['questions'])}，待你回答 {len(data['pending'])}")
    try:
        result = subprocess.run([os.environ.get('DESK_NOTIFY_SEND', 'notify-send'),
                                 'desk 夜间报告', message], capture_output=True, text=True)
        if result.returncode:
            event(db, now, None, 'notify-failed',
                  f'通知退出码 {result.returncode}：{result.stderr.strip()}')
    except OSError as exc:
        event(db, now, None, 'notify-failed', str(exc))
    return str(path)


def stop(db: Any, data: dict, now: datetime) -> dict | None:
    if any(task.get('status') == 'running' for task in data.get('background_tasks', [])):
        return None
    value = active(db, now)
    if not value:
        return None
    project = resolve_project(data.get('cwd') or os.getcwd(), db.execute('SELECT * FROM projects'))
    if not covered(value, project):
        return None
    session = data.get('session_id') or 'default'
    key = 'autopilot_continues:' + value['started_at'] + ':' + session
    count = int(setting(db, key) or 0)
    if count >= value['max_continues']:
        event(db, now, None, 'auto-limit', session)
        return None
    if db.execute('SELECT 1 FROM jobs j JOIN tickets t ON t.id=j.ticket_id '
                  "WHERE j.ended_at IS NULL AND t.claim_session IN (?, 'default') "
                  'AND t.claim_until>? LIMIT 1', (session, stamp(now))).fetchone():
        return None
    candidates = []
    for ticket in db.execute('SELECT * FROM tickets WHERE project=? AND ended_at IS NULL '
                             'ORDER BY id', (project,)).fetchall():
        claim = ticket['claim_session'] if ticket['claim_until'] and (
            parse_time(ticket['claim_until']) > now) else None
        info = ticket_info(db, ticket, now)
        if claim not in (None, session, 'default') or info['stage'] in (
                'ask', 'waiting', 'blocked'):
            continue
        if (ticket['report_state'] in ('waiting', 'blocked') and ticket['report_at']
                and (not info['answered'] or
                     parse_time(info['answered']['answered_at']) <=
                     parse_time(ticket['report_at']))):
            continue
        if db.execute("SELECT 1 FROM events WHERE ticket_id=? AND kind='auto-stuck' "
                      "AND ts>=? AND id > COALESCE((SELECT MAX(id) FROM events WHERE ticket_id=? "
                      "AND kind IN ('answer','auto-overturned')),0) LIMIT 1",
                      (ticket['id'], value['started_at'], ticket['id'])).fetchone():
            continue
        if info['stage'] != 'answered' and claim not in (session, 'default'):
            continue
        candidates.append((claim in (session, 'default'), info))
    candidates.sort(key=lambda item: (not item[0], item[1]['ticket']['id']))
    while candidates:
        ticket = candidates[0][1]['ticket']
        last_continue = db.execute(
            "SELECT ts FROM events WHERE ticket_id=? AND kind='auto-continue' "
            'AND text=? ORDER BY id DESC LIMIT 1', (ticket['id'], session)).fetchone()
        activity = session_activity(session)
        if last_continue and activity and activity > parse_time(last_continue['ts']):
            event(db, now, ticket['id'], 'auto-progress', session)
        events = db.execute('SELECT kind FROM events WHERE ticket_id=? AND ts>=? '
                            'ORDER BY id DESC', (ticket['id'], value['started_at'])).fetchall()
        continues = 0
        for row in events:
            if row['kind'] in PROGRESS:
                break
            if row['kind'] == 'auto-continue':
                continues += 1
        if continues < 3:
            break
        note = '自动档：连续 3 次催促都没有进展'
        db.execute("UPDATE tickets SET report_state='blocked',report_note=?,report_at=? "
                   'WHERE id=?', (note, stamp(now), ticket['id']))
        event(db, now, ticket['id'], 'report', note)
        event(db, now, ticket['id'], 'auto-stuck', note)
        candidates.pop(0)
    if not candidates:
        return None
    items = []
    for _, info in candidates[:3]:
        ticket = info['ticket']
        answer = info['answered']['answer'] if info['answered'] else '无'
        items.append(f"{ticket['id']}「{ticket['title']}」（已答：{answer}）")
    event(db, now, candidates[0][1]['ticket']['id'], 'auto-continue', session)
    db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)', (key, str(count + 1)))
    reason = (f"自动档：下一件 {items[0]}；其后还有 {len(candidates) - 1} 件："
              + '、'.join(items[1:])
              + '；先 desk claim 再做；按回答和推荐继续；做不下去就 '
              'desk report <工单> blocked --note "<试过的方法>"，然后换下一件。')
    return {'decision': 'block', 'reason': reason}
