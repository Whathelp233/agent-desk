"""Memory 条目检查与归档候选。"""
import re
from datetime import datetime, timedelta
from pathlib import Path


TYPES = {'user', 'feedback', 'project', 'reference'}
PROGRESS = ('进行中', '待办', '未推送', '下一步', '已提交', '待定')
DATE = re.compile(r'\b(?:20\d\d-)?(?:0?[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b')
COMMIT = re.compile(r'\b[0-9a-f]{7,40}\b')


def frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != '---':
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return {}, text
    fields = {}
    metadata_indent = None
    for line in lines[1:end]:
        match = re.match(r'^(\s*)([\w-]+):\s*(.*?)\s*$', line)
        if not match:
            continue
        indent, key, value = match.groups()
        if not indent:
            metadata_indent = 0 if key == 'metadata' else None
            if key in ('name', 'description'):
                fields[key] = value
        elif metadata_indent is not None and key == 'type':
            fields['type'] = value.strip('"\'')
    return fields, ''.join(lines[end + 1:])


def lint_file(path: Path, text: str) -> list[str]:
    issues = []
    if path.name == 'MEMORY.md':
        size = len(text.encode('utf-8'))
        if size > 4096:
            issues.append(f'索引 {size} 字节，超过 4 KB')
        for number, line in enumerate(text.splitlines(), 1):
            if len(line) > 150:
                issues.append(f'索引第 {number} 行 {len(line)} 字符，超过 150')
            for link in re.findall(r'\]\(([^)]+\.md)\)', line):
                if not (path.parent / link).is_file():
                    issues.append(f'索引第 {number} 行链接的 {link} 不存在')
        return issues
    fields, body = frontmatter(text)
    for key in ('name', 'description'):
        if not fields.get(key):
            issues.append(f'frontmatter 缺少 {key}')
    if fields.get('type') not in TYPES:
        issues.append('frontmatter 的 metadata.type 无效或缺失')
    size = len(body.encode('utf-8'))
    if size > 2048:
        issues.append(f'正文 {size} 字节，超过 2 KB')
    count = sum(bool(line.strip()) for line in body.splitlines())
    if count > 15:
        issues.append(f'正文 {count} 行，超过 15 行')
    commits = [word for word in COMMIT.findall(body)
               if any(c.isdigit() for c in word) and any(c.isalpha() for c in word)]
    if len(commits) >= 3:
        issues.append(f'含 {len(commits)} 个疑似提交号（进度应写 desk）')
    dates = DATE.findall(body)
    if len(dates) >= 4:
        issues.append(f'含 {len(dates)} 个日期（像工作日记）')
    for word in PROGRESS:
        if word in body:
            issues.append(f'含进度词「{word}」（进度和待办写 desk）')
    return issues


def archive_candidates(files: list[Path], now: datetime) -> list[Path]:
    cutoff = (now - timedelta(days=30)).timestamp()
    return [path for path in files if path.name != 'MEMORY.md'
            and frontmatter(path.read_text(encoding='utf-8'))[0].get('type') == 'project'
            and path.stat().st_mtime < cutoff]
