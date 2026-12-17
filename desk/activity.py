"""读取会话及子代理的文件心跳。"""
import re
from datetime import datetime, timezone

from .store import home


def session_activity(session: str) -> datetime | None:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session):
        return None
    directory = home() / 'activity' / session
    files = [directory / 'main', *directory.glob('agent-*')]
    times = []
    for path in files:
        try:
            if path.is_file():
                times.append(path.stat().st_mtime)
        except FileNotFoundError:
            continue
    return datetime.fromtimestamp(max(times), timezone.utc) if times else None


def running_subagents(now: datetime, stall_min: int | None = None) -> list[dict]:
    result = []
    root = home() / 'activity'
    for directory in sorted(root.glob('*')):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob('agent-*')):
            if not path.is_file():
                continue
            try:
                elapsed = now.timestamp() - path.stat().st_mtime
                agent_type = path.read_text(encoding='utf-8').strip()
            except FileNotFoundError:
                continue
            if elapsed > 6 * 3600:
                continue
            item = {'session': directory.name, 'agent_id': path.name[6:],
                    'agent_type': agent_type,
                    'idle_minutes': max(0, int(elapsed // 60))}
            if stall_min is not None:
                item['stalled'] = elapsed > stall_min * 60
            result.append(item)
    return result
