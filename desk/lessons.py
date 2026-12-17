"""可检索的工单经验。仅保留与最新通过报告对应的建议，不运行其中的内容。"""
import hashlib
import json
from pathlib import Path

from .store import event
from .workflow import latest_checks


def evidence(path, ticket):
    raw = Path(path).read_bytes()
    report = json.loads(raw)
    if (not isinstance(report, dict) or report.get('ticket') != ticket
            or report.get('status') != 'pass' or not report.get('ended_at')):
        raise ValueError('验收报告无效或与工单不符')
    return hashlib.sha256(raw).hexdigest()


def learn(db, args, now):
    from .cli import DeskError, require_ticket
    ticket = require_ticket(db, args.id)
    if ticket['end_kind'] == 'dropped':
        raise DeskError('已放弃的工单不能登记经验', 3)
    if not args.when.strip() or not args.action.strip():
        raise ValueError('请填写适用条件和做法')
    check = next((r for r in latest_checks(db, args.id) if r['name'] == args.name), None)
    if not check or check['status'] != 'pass':
        raise DeskError('需要同名验收项的最新通过报告', 3)
    item = dict(name=args.name, when=args.when.strip(), action=args.action.strip(),
                report=check['report'], sha256=evidence(check['report'], args.id))
    event(db, now, args.id, 'lesson', json.dumps(item, ensure_ascii=False))
    print(f"{args.id} 已记录 {args.name} 经验")


def lessons(db, args, now):
    rows = db.execute("""
        SELECT e.ticket_id,e.ts,e.text,t.project,t.title,t.end_kind
        FROM events e JOIN tickets t ON t.id=e.ticket_id WHERE e.kind='lesson'
        AND (? IS NULL OR t.project=?) ORDER BY e.id DESC""", (args.project, args.project))
    seen = set()
    result = []
    for row in rows:
        item = json.loads(row['text'])
        ticket = row['ticket_id']
        key = ticket, item['name']
        if key in seen:
            continue
        seen.add(key)
        text = ' '.join((row['title'], ticket, item['name'], item['when'], item['action']))
        if args.query and args.query.casefold() not in text.casefold():
            continue
        check = next((r for r in latest_checks(db, ticket) if r['name'] == item['name']), None)
        valid = bool(row['end_kind'] != 'dropped' and check and check['status'] == 'pass'
                     and check['report'] == item['report'])
        if valid:
            try:
                valid = evidence(item['report'], ticket) == item['sha256']
            except (OSError, ValueError):
                valid = False
        if valid or args.all:
            result.append(dict(**item, ticket=ticket, project=row['project'],
                               recorded_at=row['ts'], valid=valid))
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif not result:
        print('没有匹配的经验')
    else:
        for r in result:
            flag = '' if r['valid'] else '（证据失效）'
            print(f"{r['ticket']} {r['project']} {r['name']}{flag} · {r['when']}")
            print(f"  {r['action']}\n  {r['report']}")
