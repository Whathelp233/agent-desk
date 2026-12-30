"""工单级 Codex 模型建议。仅使用显式分级和已完成的验收结果。"""
import json

from .store import event

LEVELS = ('D1', 'D2', 'D3', 'D4', 'D5')
# 风险提升一档，同时设置下限，避免低估高代价任务。
RISKS = {
    'cross-repo': ('跨仓库', 3),
    'multi-host': ('跨机器', 3),
    'unclear': ('需求不明确', 3),
    'no-tests': ('缺少自动验收', 3),
    'gpu-cost': ('昂贵训练', 4),
    'core': ('核心模型改动', 4),
    'irreversible': ('不可逆操作', 4),
}
MODELS = (
    ('gpt-6-luna', 'medium', '自动验收'),
    ('gpt-6.2-sol', 'medium', '独立测试，主代理审查关键改动'),
    ('gpt-6.3-astra', 'medium', '主代理接手，独立复核'),
    ('gpt-6.3-astra', 'high', '主代理复核方案并验证实验结果'),
)


def options(parser):
    parser.add_argument('--level', type=str.upper, choices=LEVELS, help='基础难度')
    parser.add_argument('--risk', action='append', choices=RISKS, default=[],
                        help='风险项，可重复，须同时指定 --level')


def save(db, ident, args, now):
    if not args.level:
        if args.risk:
            raise ValueError('--risk 需要同时指定 --level')
        return
    risks = sorted(set(args.risk))
    db.execute('INSERT OR REPLACE INTO model_guidance VALUES(?,?,?)',
               (ident, args.level, json.dumps(risks)))
    event(db, now, ident, 'model', ' '.join([args.level, *risks]))


def failures(db, ident):
    """按验收名统计上次通过后的失败数，环境错误及未完成项不计。"""
    counts = {}
    for name, status in db.execute(
            "SELECT name,status FROM acceptance_runs WHERE ticket_id=? "
            "AND ended_at IS NOT NULL AND status IN ('pass','fail') ORDER BY id", (ident,)):
        counts[name] = counts.get(name, 0) + 1 if status == 'fail' else 0
    return max(counts.values(), default=0)


def recommend(level, risks, failed):
    base = int(level[1])
    difficulty = min(5, max([base + bool(risks)] + [RISKS[key][1] for key in risks]))
    # Luna 可返工一次，Sol 首次失败即升级。Astra High 到顶后人工复核。
    start = max(0, difficulty - 2)
    step = max(0, failed - 1) if start == 0 else failed
    index = min(3, start + step)
    model, effort, review = MODELS[index]
    if start + step > 3:
        review = '暂停重试，重新评估方案与验收条件'
    return dict(level=level, risks=risks, effective_level=f'D{difficulty}',
                failures=failed, model=model, reasoning_effort=effort, review=review)


def read(db, ident):
    row = db.execute('SELECT level,risks FROM model_guidance WHERE ticket_id=?',
                     (ident,)).fetchone()
    if row:
        return recommend(row[0], json.loads(row[1]), failures(db, ident))


def describe(data):
    if not data:
        return '未分级，可用 desk model 工单号 --level D1 至 D5 设置'
    risks = '、'.join(RISKS[key][0] for key in data['risks']) or '无附加风险'
    return (f"模型建议 {data['level']} → {data['effective_level']}（{risks}，"
            f"同项失败 {data['failures']} 次） {data['model']} {data['reasoning_effort']}"
            f" · {data['review']}")


def command(db, args, now):
    from .cli import check_owner, require_ticket
    if args.clear or args.level or args.risk:
        check_owner(db, args.id)
        if args.clear:
            if args.risk or args.level:
                raise ValueError('--clear 不能与 --level 或 --risk 一起使用')
            db.execute('DELETE FROM model_guidance WHERE ticket_id=?', (args.id,))
            event(db, now, args.id, 'model', 'clear')
        else:
            save(db, args.id, args, now)
    else:
        require_ticket(db, args.id)
    data = read(db, args.id)
    print(json.dumps(data, ensure_ascii=False) if args.json else describe(data))
