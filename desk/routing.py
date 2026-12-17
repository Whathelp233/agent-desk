"""Workspace-scoped discovery. Metadata only: never execute or load skill bodies."""
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import tempfile

from .store import home


def registry():
    return home() / 'routing.json'


def strings(items):
    return isinstance(items, list) and all(isinstance(x, str) and x.strip() for x in items)


def absolute(value, *, resolve=True):
    if not isinstance(value, str) or not Path(value).expanduser().is_absolute():
        raise ValueError('索引路径须使用绝对路径或 ~/ 前缀')
    path = Path(value).expanduser()
    return path.resolve() if resolve else path


class Catalog:
    def __init__(self, data):
        if not isinstance(data, dict) or data.get('version') != 1:
            raise ValueError('不支持的路由索引版本')
        spaces = data.get('spaces')
        skills = data.get('skills')
        if not isinstance(spaces, dict) or not isinstance(skills, list):
            raise ValueError('索引缺少 spaces 或 skills')
        self.roots = {}
        self.skills = {}
        for name, paths in spaces.items():
            if not re.fullmatch(r'[a-zA-Z0-9_.-]+', name) or not strings(paths) or not paths:
                raise ValueError('工作空间名称或根目录无效')
            for value in paths:
                root = absolute(value)
                if root in self.roots or root == root.parent:
                    raise ValueError('工作空间路径重复或范围过大')
                self.roots[root] = name
        for item in skills:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                raise ValueError('技能缺少 id')
            key = item['id']
            if key in self.skills or not re.fullmatch(r'[a-zA-Z0-9_.-]+', key):
                raise ValueError('技能 id 无效或重复')
            for field in ('spaces', 'terms', 'exclude', 'conflicts'):
                if not strings(item.get(field, [])):
                    raise ValueError(f'{key} 的 {field} 须为非空字符串数组')
            scope = item.get('spaces', [])
            if not scope or (scope != ['*'] and any(name not in spaces for name in scope)) or not item.get('terms'):
                raise ValueError(f'{key} 的作用域或关键词无效')
            path = absolute(item.get('path'), resolve=False)
            self.skills[key] = dict(item, path=str(path))
        for key, item in self.skills.items():
            conflicts = set(item.get('conflicts', []))
            if key in conflicts or any(other not in self.skills for other in conflicts):
                raise ValueError(f'{key} 的冲突声明无效')
        self.cases = data.get('cases', [])
        if not isinstance(self.cases, list):
            raise ValueError('cases 必须是数组')

    def space(self, cwd):
        directory = Path(cwd).expanduser().resolve()
        for root in (directory, *directory.parents):
            if root in self.roots:
                return self.roots[root]
        return None

    def candidates(self, space):
        for item in self.skills.values():
            if item['spaces'] == ['*'] or space in item['spaces']:
                yield item

    def route(self, cwd, query):
        space = self.space(cwd)
        query = query.casefold()
        scored = []
        for item in self.candidates(space):
            def match(term):
                term = term.casefold()
                if term not in query:
                    return False
                if term.isascii() and term.isalnum():
                    return bool(re.search(r'(?<![a-z0-9])' + re.escape(term) + r'(?![a-z0-9])', query))
                return True
            if any(match(t) for t in item.get('exclude', [])):
                continue
            hits = sorted({t.casefold() for t in item['terms'] if match(t)})
            if not hits or not Path(item['path']).is_file():
                continue
            score = 2 * min(3, len(hits)) + int(item['spaces'] != ['*'])
            scored.append(dict(id=item['id'], score=score, hits=hits[:3], path=str(absolute(item['path']))))
        selected = []
        paths = set()
        suppressed = 0
        for candidate in sorted(scored, key=lambda x: (-x['score'], x['id'])):
            key = candidate['id']
            if candidate['path'] in paths or any(
                other['id'] in self.skills[key].get('conflicts', []) or
                key in self.skills[other['id']].get('conflicts', []) for other in selected
            ):
                suppressed += 1
                continue
            paths.add(candidate['path'])
            selected.append(candidate)
            if len(selected) == 3:
                break
        return dict(space=space, matches=selected, suppressed=suppressed)

    def audit(self):
        missing = sorted(k for k, v in self.skills.items() if not Path(v['path']).is_file())
        absent = sorted({v for p, v in self.roots.items() if not p.is_dir()})
        wrong = []
        loss = 0.
        for i, case in enumerate(self.cases, 1):
            if (not isinstance(case, dict) or not isinstance(case.get('query'), str)
                    or 'expected' not in case or not isinstance(case.get('expected'), (str, type(None)))):
                raise ValueError(f'评测用例 {i} 无效')
            gold = case['expected']
            if gold is not None and gold not in self.skills:
                raise ValueError(f'评测用例 {i} 标签未登记')
            result = self.route(absolute(case.get('cwd')), case['query'])
            matches = result['matches']
            if (matches[0]['id'] if matches else None) != gold:
                wrong.append(i)
            # Explicit abstention class. A missed label receives the probability floor.
            weights = {m['id']: math.exp(m['score']) for m in matches}
            weights[None] = 1.
            loss -= math.log(max(1e-12, weights.get(gold, 0.) / sum(weights.values())))
        n = len(self.cases)
        return dict(spaces=len(set(self.roots.values())), skills=len(self.skills),
                    missing=missing, missing_spaces=absent, cases=n, wrong=wrong,
                    top1=round(1-len(wrong)/n, 4) if n else None,
                    cross_entropy=round(loss/n, 5) if n else None,
                    ok=not (missing or absent or wrong))


def load():
    return Catalog(json.loads(registry().read_text(encoding='utf-8')))


def ticket_hint(ticket):
    if not registry().is_file() or ticket['ended_at']:
        return ''
    try:
        result = load().route(ticket['dir'], ticket['title'])
        ids = [m['id'] for m in result['matches']]
        return '建议入口：' + '、'.join(ids) if ids else ''
    except (OSError, ValueError, RuntimeError):
        return '技能索引不可用，请运行 desk govern'


def hint(cwd):
    if not registry().is_file():
        return ''
    try:
        catalog = load()
        space = catalog.space(cwd)
        if space:
            return f'Desk 当前空间 {space}。按任务用 desk route 查询相关技能，切换目录后重新查询。'
        return ''
    except (OSError, ValueError, RuntimeError):
        return 'Desk 技能索引不可用，运行 desk govern 查看。'


def run(args):
    try:
        catalog = load()
    except RuntimeError as exc:
        raise ValueError('索引路径无法解析') from exc
    if args.command == 'route':
        result = catalog.route(args.cwd, args.query)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print('工作空间：' + (result['space'] or '未登记，仅限全局'))
            for item in result['matches']:
                print(f"{item['id']} · {', '.join(item['hits'])} · {item['path']}")
            if not result['matches']:
                print('无匹配技能')
        return 0
    result = catalog.audit()
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0 if result['ok'] else 1


def watch():
    """Audit changed registrations and referenced paths, without touching their contents."""
    src = registry()
    if not src.is_file():
        return
    output = home() / 'routing-audit.json'
    try:
        raw = src.read_bytes()
        catalog = Catalog(json.loads(raw))
        digest = hashlib.sha256(raw)
        for p in [*catalog.roots, *(Path(v['path']) for v in catalog.skills.values())]:
            try:
                stat = p.stat()
                signature = (str(p.resolve()), stat.st_mode, stat.st_mtime_ns if p.is_file() else None)
            except FileNotFoundError:
                signature = (str(p), None)
            digest.update(repr(signature).encode())
        key = digest.hexdigest()
        if output.is_file():
            try:
                old = json.loads(output.read_text())
                if isinstance(old, dict) and old.get('digest') == key:
                    return
            except ValueError:
                pass
        result = dict(digest=key, **catalog.audit())
    except (OSError, ValueError, RuntimeError) as exc:
        result = dict(ok=False, error=str(exc))
    try:
        content = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
        if output.is_file() and output.read_bytes() == content.encode():
            return
        with tempfile.NamedTemporaryFile(dir=output.parent, mode='w', delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(content)
                f.close()
                tmp.replace(output)
            finally:
                tmp.unlink(missing_ok=True)
        if not result['ok']:
            print('技能索引巡查发现异常，请运行 desk govern', file=sys.stderr)
    except OSError as exc:
        print(f'无法保存技能巡查结果：{exc}', file=sys.stderr)
