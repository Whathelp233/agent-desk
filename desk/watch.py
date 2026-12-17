"""后台任务和认领的巡查状态。"""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .activity import running_subagents, session_activity
from .jobs import lock_capacity, lock_holders, lock_is_full, notify, sync_jobs
from .model import parse_time, stamp
from .store import event, setting, ticket_info


def holder_description(holder: dict, include_ticket: bool = False) -> str:
    if holder['job'] is None:
        return f"被进程 {holder['pid']} 占着 {holder['minutes']} 分钟"
    prefix = f"被 {holder['ticket']}" if include_ticket else '被'
    return f"{prefix}「{holder['title']}」的 {holder['name']} 占着 {holder['minutes']} 分钟"


def snapshot(db: Any, now: datetime, stall_min: int = 20, idle_min: int = 30,
             answer_min: int = 30, subagent_stall_min: int = 20) -> dict:
    result: dict[str, list] = {'running': [], 'queued': [], 'failed': [], 'stalled': [], 'idle': [],
                               'unclaimed': [], 'subagents': []}
    result['acceptance'] = [
        dict(ticket=r['ticket_id'], name=r['name'], status=r['status'],
             locks=json.loads(r['locks']), since=r['submitted_at'])
        for r in db.execute('SELECT * FROM acceptance_runs WHERE ended_at IS NULL ORDER BY id')
    ]
    result['subagents'] = running_subagents(now, subagent_stall_min)
    jobs = db.execute(
        'SELECT j.*, t.title, t.project, t.report_at FROM jobs j '
        'JOIN tickets t ON t.id=j.ticket_id WHERE t.ended_at IS NULL ORDER BY j.id'
    ).fetchall()
    for job in jobs:
        base = {'ticket': job['ticket_id'], 'title': job['title']}
        if not job['ended_at']:
            if job['waiting_lock']:
                waited = db.execute(
                    "SELECT id,ts,text FROM events WHERE ticket_id=? AND kind='lock-wait' "
                    'AND (text=? OR text LIKE ?) ORDER BY id DESC LIMIT 1',
                    (job['ticket_id'], str(job['id']), f"{job['id']} %"),
                ).fetchone()
                spec = next((spec for spec in json.loads(job['locks'])
                             if spec.split(':')[0] == job['waiting_lock']),
                            job['waiting_lock'])
                if waited and waited['text'].endswith(' 单步'):
                    spec = waited['text'].split()[1]
                count = lock_capacity(spec)
                since = parse_time(waited['ts'] if waited else job['started_at'])
                minutes = max(0, int((now - since).total_seconds() // 60))
                holders = []
                for holder in lock_holders(job['waiting_lock']):
                    ticket = db.execute('SELECT title FROM tickets WHERE id=?',
                                        (holder['ticket'],)).fetchone()
                    held_minutes = max(0, int((now - parse_time(holder['since']))
                                              .total_seconds() // 60))
                    holders.append({'job': holder['job'], 'ticket': holder['ticket'],
                                    'title': ticket['title'] if ticket else None,
                                    'name': holder['job_name'], 'pid': holder['pid'],
                                    'since': holder['since'], 'minutes': held_minutes,
                                    'step': holder['step']})
                wait_id = waited['id'] if waited else stamp(since)
                if count == 1 or lock_is_full(job['waiting_lock'], count):
                    queued = {**base, 'name': job['name'],
                              'lock': job['waiting_lock'], 'minutes': minutes,
                              'since': stamp(since), 'held_by': holders,
                              '_wait': f"{job['id']}:{wait_id}"}
                    if count > 1:
                        queued['capacity'] = count
                    result['queued'].append(queued)
                    continue
            minutes = max(0, int((now - parse_time(job['started_at'])).total_seconds() // 60))
            result['running'].append({**base, 'name': job['name'], 'minutes': minutes})
            path = Path(job['log_dir']) / 'out.log' if job['log_dir'] else None
            if path and path.is_file():
                updated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                acquired = db.execute(
                    "SELECT ts FROM events WHERE ticket_id=? AND kind='lock-acquired' "
                    'AND (text=? OR text LIKE ?) ORDER BY id DESC LIMIT 1',
                    (job['ticket_id'], str(job['id']), f"{job['id']} %"),
                ).fetchone()
                if acquired:
                    updated = max(updated, parse_time(acquired['ts']))
                minutes = max(0, int((now - updated).total_seconds() // 60))
                if (now - updated).total_seconds() > (job['stall_min'] or stall_min) * 60:
                    result['stalled'].append({**base, 'minutes': minutes, '_job': job,
                                              '_updated': updated})
        elif job['exit_code'] != 0:
            end_event = db.execute(
                "SELECT id FROM events WHERE ticket_id=? AND ts=? "
                "AND kind IN ('job-end','job-lost') ORDER BY id DESC LIMIT 1",
                (job['ticket_id'], job['ended_at']),
            ).fetchone()
            handled = db.execute(
                "SELECT 1 FROM events WHERE ticket_id=? AND kind IN "
                "('report','log','done','drop','claim','run','answer','ask') "
                "AND (ts>? OR (ts=? AND id>?)) LIMIT 1",
                (job['ticket_id'], job['ended_at'], job['ended_at'],
                 end_event['id'] if end_event else 0),
            ).fetchone()
            if not handled and (not job['report_at'] or job['report_at'] <= job['ended_at']):
                result['failed'].append({**base, 'exit_code': job['exit_code']})
    tickets = db.execute(
        'SELECT * FROM tickets WHERE ended_at IS NULL AND claim_session IS NOT NULL '
        'AND claim_until IS NOT NULL'
    ).fetchall()
    for ticket in tickets:
        if parse_time(ticket['claim_until']) <= now or any(
                item['ticket'] == ticket['id'] for item in result['running'] + result['queued'] + result['acceptance']):
            continue
        latest = db.execute(
            "SELECT * FROM events WHERE ticket_id=? AND kind NOT IN "
            "('claim-idle','job-stall','answer-unclaimed','queue-long',"
            "'notify-failed','sync-unknown') ORDER BY id DESC LIMIT 1",
            (ticket['id'],),
        ).fetchone()
        if latest:
            updated = parse_time(latest['ts'])
            if ticket['claim_session'] != 'default':
                activity = session_activity(ticket['claim_session'])
                if activity:
                    updated = max(updated, activity)
            minutes = max(0, int((now - updated).total_seconds() // 60))
            if (now - updated).total_seconds() >= idle_min * 60:
                result['idle'].append({'ticket': ticket['id'], 'title': ticket['title'],
                                       'minutes': minutes, '_event': latest['id']})
    since = setting(db, 'answer_watch_since')
    if since:
        for ticket in db.execute('SELECT * FROM tickets WHERE ended_at IS NULL'):
            info = ticket_info(db, ticket, now)
            if info['stage'] != 'answered':
                continue
            answer = info['answered']
            answered_at = parse_time(answer['answered_at'])
            elapsed = (now - answered_at).total_seconds()
            if answered_at >= parse_time(since) and elapsed > answer_min * 60:
                result['unclaimed'].append({
                    'ticket': ticket['id'], 'title': ticket['title'],
                    'minutes': int(elapsed // 60), '_question': answer['id'],
                })
    return result


def watch(db: Any, now: datetime, stall_min: int, idle_min: int,
          answer_min: int = 30, subagent_stall_min: int = 20, queue_min: int = 30) -> str:
    from .autopilot import config, make_report
    value = config(db)
    if value and parse_time(value['until']) <= now:
        make_report(db, value, now)
    lost = sync_jobs(db, now)
    db.execute("INSERT OR IGNORE INTO kv(key,value) VALUES('answer_watch_since',?)",
               (stamp(now),))
    state = snapshot(db, now, stall_min, idle_min, answer_min, subagent_stall_min)
    queued = 0
    for item in state['queued']:
        if (now - parse_time(item['since'])).total_seconds() <= queue_min * 60:
            continue
        notified = db.execute(
            "SELECT 1 FROM events WHERE kind='queue-long' AND text=? LIMIT 1",
            (item['_wait'],),
        ).fetchone()
        if not notified:
            event(db, now, item['ticket'], 'queue-long', item['_wait'])
            message = f"排队 {item['minutes']} 分钟等 {item['lock']}"
            if item['held_by']:
                message += '：' + '、'.join(holder_description(holder)
                                           for holder in item['held_by'])
            else:
                message += '，查不到占用者'
            notify(db, now, item['ticket'], message)
            queued += 1
    stalled = idle = unclaimed = 0
    for item in state['stalled']:
        job = item['_job']
        last = db.execute(
            "SELECT ts FROM events WHERE ticket_id=? AND kind='job-stall' AND text=? "
            'ORDER BY id DESC LIMIT 1', (item['ticket'], str(job['id'])),
        ).fetchone()
        if not last or item['_updated'] > parse_time(last['ts']):
            event(db, now, item['ticket'], 'job-stall', str(job['id']))
            notify(db, now, item['ticket'], f"后台任务 {item['minutes']} 分钟没有新输出，可能卡住")
            stalled += 1
    for item in state['idle']:
        last = db.execute(
            "SELECT id FROM events WHERE ticket_id=? AND kind='claim-idle' "
            'ORDER BY id DESC LIMIT 1', (item['ticket'],),
        ).fetchone()
        if not last or last['id'] < item['_event']:
            event(db, now, item['ticket'], 'claim-idle')
            notify(db, now, item['ticket'], f"标着在做，但 {item['minutes']} 分钟没有动静")
            idle += 1
    for item in state['unclaimed']:
        notified = db.execute(
            "SELECT 1 FROM events WHERE ticket_id=? AND kind='answer-unclaimed' "
            'AND text=? LIMIT 1', (item['ticket'], str(item['_question'])),
        ).fetchone()
        if not notified:
            event(db, now, item['ticket'], 'answer-unclaimed', str(item['_question']))
            notify(db, now, item['ticket'], f"已答 {item['minutes']} 分钟，还没人接手")
            unclaimed += 1
    subagent_stalled = 0
    for item in state['subagents']:
        key = 'subagent-stall:' + item['agent_id']
        if item['stalled'] and not setting(db, key):
            ticket = db.execute(
                'SELECT id,title FROM tickets WHERE ended_at IS NULL AND claim_session=? '
                'AND claim_until>? ORDER BY id LIMIT 1',
                (item['session'], stamp(now))).fetchone()
            title = ticket['title'] if ticket else 'desk：会话内子代理'
            ticket_id = ticket['id'] if ticket else None
            db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)', (key, '1'))
            notify(db, now, ticket_id,
                   f"会话内子代理（{item['agent_type']}）{item['idle_minutes']} 分钟没有动作，可能卡住",
                   title=title)
            subagent_stalled += 1
    return (f'巡查：丢失 {lost} 件，卡住 {stalled} 件，没人做 {idle} 件，'
            f'没人接手 {unclaimed} 件，子代理卡住 {subagent_stalled} 件，排队过久 {queued} 件')


def public_state(state: dict) -> dict:
    return {key: [{k: v for k, v in item.items() if not k.startswith('_')}
                  for item in items] for key, items in state.items()}
