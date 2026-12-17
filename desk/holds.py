"""命令与 hold 的纯匹配。"""
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .model import parse_time

PROGRAM = re.compile(
    r'(?<![A-Za-z0-9_./-])(?:[\w.~-]+/|/)*(?:ssh|scp|sftp|rsync|sshpass|mosh|llssh(?:\.py)?)'
    r'(?![A-Za-z0-9_.-])'
)
DESK_LIFT = re.compile(
    r'(?<![A-Za-z0-9_./-])(?:[\w.~-]+/|/)*desk\s+hold\s+lift\b'
)
DB_PATH = re.compile(r'desk\.db|\$\{?DESK_HOME\}?|agent-desk/state')
DB_WRITE = re.compile(r'\b(?:insert|update|delete|replace|drop|alter|create|attach|vacuum)\b', re.I)
FILE_WRITE = re.compile(
    r'(?<![A-Za-z0-9_./-])(?:rm|mv|truncate|shred)\b[^;&|\n]*'
    r'(?:desk\.db|\$\{?DESK_HOME\}?|agent-desk/state)'
    r'|>{1,2}\s*[^;&|\n]*?(?:desk\.db|\$\{?DESK_HOME\}?|agent-desk/state)'
)


@dataclass(frozen=True)
class Match:
    id: str
    name: str = ''
    host: str = ''
    reason: str = ''


def is_ssh(command: str) -> bool:
    return bool(PROGRAM.search(command))


def active(hold: Any, now: datetime) -> bool:
    return not hold['lifted_forever'] and (
        not hold['lifted_until'] or parse_time(hold['lifted_until']) <= now
    )


def check_command(command: str, holds: list[Any], now: datetime) -> Match | None:
    if DESK_LIFT.search(command) or (
        (DB_PATH.search(command) and DB_WRITE.search(command)) or FILE_WRITE.search(command)
    ):
        return Match('self-protect')
    if is_ssh(command):
        for hold in holds:
            if active(hold, now):
                for host in json.loads(hold['hosts_json']):
                    pattern = r'(?<![A-Za-z0-9.-])' + re.escape(host) + r'(?![A-Za-z0-9.-])'
                    if re.search(pattern, command):
                        return Match(hold['id'], hold['name'], host, hold['reason'])
    return None
