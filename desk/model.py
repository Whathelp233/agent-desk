"""工单阶段、项目和时间计算。"""
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def now_time() -> datetime:
    value = os.environ.get('DESK_NOW')
    result = datetime.fromisoformat(value) if value else datetime.now().astimezone()
    if result.tzinfo is None:
        raise ValueError('DESK_NOW 必须包含时区')
    return result.astimezone(timezone.utc)


def stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def duration(value: str) -> timedelta:
    match = re.fullmatch(r'([0-9]+)([mhd])', value)
    if not match or int(match[1]) <= 0:
        raise ValueError(f'时长 {value} 无效，期望正数加 m、h 或 d')
    return timedelta(seconds=int(match[1]) * {'m': 60, 'h': 3600, 'd': 86400}[match[2]])


def end_date(value: str, now: datetime) -> datetime:
    local_now = now.astimezone()
    short = bool(re.fullmatch(r'\d{2}-\d{2}', value))
    date = datetime.strptime(f'{local_now.year}-{value}' if short else value, '%Y-%m-%d')
    date = date.replace(hour=23, minute=59, second=59).astimezone()
    if short and date < local_now:
        date = date.replace(year=date.year + 1)
    return date.astimezone(timezone.utc)


def stage(
    ticket: Any, question: Any, active_jobs: int, dependency_ended: bool, now: datetime,
    answered: Any = None,
) -> str:
    if ticket['ended_at']:
        return ticket['end_kind']
    if question:
        return 'ask'
    claimed = ticket['claim_until'] and parse_time(ticket['claim_until']) > now
    if (answered and (not ticket['report_at']
                      or parse_time(answered['answered_at']) > parse_time(ticket['report_at']))):
        return 'running' if active_jobs or claimed else 'answered'
    if ticket['report_state'] == 'ready':
        return 'review'
    if ticket['report_state'] == 'blocked':
        return 'blocked'
    if active_jobs or claimed:
        return 'running'
    if ticket['report_state'] == 'waiting' or (ticket['after_id'] and not dependency_ended):
        return 'waiting'
    return 'idle'


def registered_project(path: str, projects: Any) -> str | None:
    import json
    resolved = os.path.realpath(os.path.expanduser(path))
    matches = []
    for project in projects:
        for prefix in json.loads(project['prefixes_json']):
            prefix = os.path.realpath(os.path.expanduser(prefix))
            if os.path.commonpath([resolved, prefix]) == prefix:
                matches.append((len(prefix), project['name']))
    return max(matches)[1] if matches else None


def resolve_project(path: str, projects: Any) -> str:
    resolved = os.path.realpath(os.path.expanduser(path))
    registered = registered_project(resolved, projects)
    if registered is not None:
        return registered
    result = subprocess.run(
        ['git', '-C', resolved, 'rev-parse', '--show-toplevel'], capture_output=True, text=True
    )
    return Path(result.stdout.strip() if result.returncode == 0 else resolved).name
