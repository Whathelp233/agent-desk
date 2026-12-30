"""显式的工单依赖、父子关系和验收条件。"""
import json
import os
from pathlib import Path
import shutil

from . import guidance
from .store import event, get_ticket, ticket_info


def edges(db, ident, kind):
    return [row[0] for row in db.execute(
        'SELECT prerequisite FROM workflow_edges WHERE owner=? AND kind=? ORDER BY rowid',
        (ident, kind))]


def unmet(db, ident, *, children=False):
    # 只有显式放弃的子任务可以从范围中移除；硬依赖不能以 drop 代替成功。
    return [row[0] for row in db.execute(
        """SELECT e.prerequisite FROM workflow_edges e
           LEFT JOIN tickets t ON t.id=e.prerequisite
           WHERE e.owner=? AND ((e.kind='needs' AND t.end_kind IS NOT 'done')
           OR (? AND e.kind='child' AND t.ended_at IS NULL)) ORDER BY e.rowid""",
        (ident, children))]


def active_check(db, ident):
    return db.execute("SELECT 1 FROM acceptance_runs WHERE ticket_id=? AND ended_at IS NULL",
                      (ident,)).fetchone() is not None


def latest_checks(db, ident):
    return list(db.execute("""
        SELECT c.name, COALESCE(r.status,'missing') AS status, r.report
        FROM required_checks c LEFT JOIN acceptance_runs r ON r.id=(
          SELECT MAX(id) FROM acceptance_runs WHERE ticket_id=c.ticket_id AND name=c.name AND id>c.after_run)
        WHERE c.ticket_id=? ORDER BY c.name""", (ident,)))


def invalidate(db, ident):
    # 保留历史报告，只有新运行才能满足当前工作范围。
    db.execute("UPDATE tickets SET report_state=NULL WHERE id=? AND report_state='ready'",
               (ident,))
    db.execute("UPDATE required_checks SET after_run=(SELECT COALESCE(MAX(id),0) "
               "FROM acceptance_runs WHERE ticket_id=?) WHERE ticket_id=?", (ident, ident))


def managed(db, ident):
    return db.execute("SELECT 1 FROM required_checks WHERE ticket_id=? UNION ALL "
                      "SELECT 1 FROM workflow_edges WHERE owner=? OR prerequisite=? LIMIT 1",
                      (ident, ident, ident)).fetchone() is not None


def before_job(db, args):
    from .cli import DeskError
    guard(db, args.id)
    if not managed(db, args.id):
        return
    if active_check(db, args.id):
        raise DeskError('工单正在验收，请等验收结束再启动后台工作', 3)
    # 用当前 Desk 直接包装验收时，该验收只替换同名结果。
    if args.program[1:3] == ['accept', args.id]:
        exe = shutil.which(args.program[0])
        if exe and Path(exe).resolve() == Path(__file__).resolve().parents[1] / 'bin/desk':
            return
    invalidate(db, args.id)


def guard(db, ident, *, final=False, review=False):
    from .cli import DeskError
    pending = unmet(db, ident, children=final or review)
    if pending:
        raise DeskError('未完成的工单：' + '、'.join(pending), 3)
    if final or (review and managed(db, ident)):
        # desk run 在自己的作业内可执行验收，但关单时连这个作业也必须结束。
        own = os.environ.get('DESK_JOB_ID') if final else None
        jobs = db.execute('SELECT id FROM jobs WHERE ticket_id=? AND ended_at IS NULL',
                          (ident,))
        if any(str(j[0]) != own for j in jobs):
            raise DeskError('仍有后台工作未结束，请在结束后验收', 3)
    if review:
        problems = [f"{r['name']}={r['status']}" for r in latest_checks(db, ident)
                    if r['status'] != 'pass']
        if problems:
            raise DeskError('验收尚未通过：' + '、'.join(problems), 3)


def configure(db, ident, args, now):
    from .cli import DeskError, require_ticket
    parent = getattr(args, 'parent', None)
    for dep in dict.fromkeys(getattr(args, 'needs', [])):
        require_ticket(db, dep)
        if dep == ident:
            raise DeskError('不能依赖自己', 2)
        db.execute("INSERT INTO workflow_edges VALUES(?,?,'needs')", (ident, dep))
    if parent:
        require_ticket(db, parent, True)
        if active_check(db, parent):
            raise DeskError('父工单正在验收', 3)
        # 新工单只会新增一条指向自己的边，检查新工单能否反向到达父工单。
        cycle = db.execute("""
            WITH RECURSIVE paths(id) AS (
              SELECT ? UNION SELECT e.prerequisite FROM workflow_edges e JOIN paths p ON e.owner=p.id
              UNION SELECT t.after_id FROM tickets t JOIN paths p ON t.id=p.id WHERE t.after_id IS NOT NULL
            ) SELECT 1 FROM paths WHERE id=?""", (ident, parent)).fetchone()
        if cycle:
            raise DeskError('父子任务和前置条件形成循环', 2)
        db.execute("INSERT INTO workflow_edges VALUES(?,?,'child')", (parent, ident))
        invalidate(db, parent)
        event(db, now, parent, 'child', ident)
    for name in dict.fromkeys(getattr(args, 'check', [])):
        db.execute('INSERT INTO required_checks(ticket_id,name) VALUES(?,?)', (ident, name))


def describe(db, ident):
    advice = guidance.read(db, ident)
    if advice:
        print(guidance.describe(advice))
    parent = db.execute("SELECT owner FROM workflow_edges WHERE prerequisite=? AND kind='child'",
                        (ident,)).fetchone()
    if parent:
        print('父工单：' + parent[0])
    for kind, label in (('needs', '前置'), ('child', '子工单')):
        for dep in edges(db, ident, kind):
            t = get_ticket(db, dep)
            print(f"{label}：{dep} {t['end_kind'] or '未结束'} {t['title']}")
    for row in latest_checks(db, ident):
        print(f"验收：{row['name']} {row['status']} {row['report'] or ''}".rstrip())


def plan(db, args, now):
    from .cli import require_ticket
    todo = [(args.id, 0)]
    rows = []
    while todo:
        ident, depth = todo.pop()
        ticket = require_ticket(db, ident)
        stage = ticket_info(db, ticket, now)['stage']
        children = edges(db, ident, 'child')
        pending = unmet(db, ident, children=True)
        after = ticket['after_id']
        if after and not get_ticket(db, after)['ended_at'] and after not in pending:
            pending.append(after)
        checks = {r['name']: r['status'] for r in latest_checks(db, ident)}
        rows.append(dict(id=ident, depth=depth, title=ticket['title'], stage=stage,
                         needs=edges(db, ident, 'needs'), waiting_for=pending, checks=checks,
                         available=stage in ('idle', 'answered') and not pending))
        advice = guidance.read(db, ident)
        if advice:
            rows[-1]['guidance'] = advice
        todo.extend((child, depth + 1) for child in reversed(children))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
        return
    for row in rows:
        wait = ' 等 ' + ', '.join(row['waiting_for']) if row['waiting_for'] else ''
        check = ' '.join(f'{n}={s}' for n, s in row['checks'].items())
        state = '可接手' if row['available'] else row['stage']
        print(f"{'  '*row['depth']}{row['id']} {state} {row['title']}{wait} {check}".rstrip())
        if 'guidance' in row:
            print('  ' * (row['depth'] + 1) + guidance.describe(row['guidance']))
