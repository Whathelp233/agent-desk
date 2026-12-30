"""SQLite 存储与事务。"""
import os
import sqlite3
from pathlib import Path
from typing import Any

from .model import stage, stamp

SCHEMA = '''
CREATE TABLE IF NOT EXISTS tickets(
    id TEXT PRIMARY KEY, title TEXT NOT NULL, project TEXT NOT NULL, dir TEXT NOT NULL,
    start_commit TEXT, after_id TEXT, created_at TEXT NOT NULL, ended_at TEXT, end_kind TEXT,
    end_note TEXT, report_state TEXT, report_note TEXT, report_at TEXT,
    claim_session TEXT, claim_until TEXT
);
CREATE TABLE IF NOT EXISTS model_guidance(
    ticket_id TEXT PRIMARY KEY, level TEXT NOT NULL, risks TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_edges(
    owner TEXT NOT NULL, prerequisite TEXT NOT NULL, kind TEXT NOT NULL,
    PRIMARY KEY(owner, prerequisite, kind)
);
CREATE INDEX IF NOT EXISTS workflow_reverse ON workflow_edges(prerequisite, kind);
CREATE TABLE IF NOT EXISTS required_checks(
    ticket_id TEXT NOT NULL, name TEXT NOT NULL, after_run INTEGER DEFAULT 0,
    PRIMARY KEY(ticket_id, name)
);
CREATE TABLE IF NOT EXISTS acceptance_runs(
    id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL, name TEXT NOT NULL,
    status TEXT NOT NULL, submitted_at TEXT NOT NULL, ended_at TEXT,
    queue_seconds REAL, wall_seconds REAL, locks TEXT NOT NULL, report TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS acceptance_ticket ON acceptance_runs(ticket_id, name, id);
CREATE TABLE IF NOT EXISTS questions(
    id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL, text TEXT NOT NULL, rec TEXT NOT NULL,
    options_json TEXT NOT NULL, asked_at TEXT NOT NULL, answered_at TEXT, answer TEXT
);
CREATE TABLE IF NOT EXISTS holds(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, hosts_json TEXT NOT NULL, reason TEXT NOT NULL,
    source TEXT, created_at TEXT NOT NULL, lifted_until TEXT,
    lifted_forever INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs(
    id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL, name TEXT, unit TEXT, started_at TEXT,
    ended_at TEXT, exit_code INTEGER, log_dir TEXT, stall_min INTEGER,
    locks TEXT NOT NULL DEFAULT '[]', waiting_lock TEXT, notify_success INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL, ticket_id TEXT, kind TEXT NOT NULL,
    text TEXT, actor TEXT
);
CREATE TABLE IF NOT EXISTS projects(name TEXT PRIMARY KEY, prefixes_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS parks(project TEXT PRIMARY KEY, until TEXT NOT NULL);
'''


def home() -> Path:
    return Path(os.environ.get('DESK_HOME', '~/agent-desk/state')).expanduser()


def connect() -> sqlite3.Connection:
    home().mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(home() / 'desk.db', timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=5000')
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript(SCHEMA)
    columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    for name, definition in (('stall_min', 'INTEGER'),
                             ('locks', "TEXT NOT NULL DEFAULT '[]'"),
                             ('waiting_lock', 'TEXT'),
                             ('notify_success', 'INTEGER NOT NULL DEFAULT 0')):
        if name not in columns:
            db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
    columns = {row[1] for row in db.execute("PRAGMA table_info(questions)")}
    for name in ('auto', 'confirmed'):
        if name not in columns:
            db.execute(f'ALTER TABLE questions ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0')
    return db


def session_id() -> str:
    return (os.environ.get('DESK_SESSION_ID') or os.environ.get('CLAUDE_CODE_SESSION_ID')
            or os.environ.get('CLAUDE_SESSION_ID') or os.environ.get('CODEX_SESSION_ID')
            or os.environ.get('CODEX_THREAD_ID') or 'default')


def event(
    db: sqlite3.Connection, now: Any, ticket_id: str | None, kind: str, text: str = ''
) -> None:
    db.execute('INSERT INTO events(ts,ticket_id,kind,text,actor) VALUES(?,?,?,?,?)',
               (stamp(now), ticket_id, kind, text, session_id()))


def get_ticket(db: sqlite3.Connection, ticket_id: str) -> sqlite3.Row | None:
    return db.execute('SELECT * FROM tickets WHERE id=?', (ticket_id,)).fetchone()


def ticket_info(db: sqlite3.Connection, ticket: sqlite3.Row, now: Any) -> dict[str, Any]:
    question = db.execute(
        'SELECT * FROM questions WHERE ticket_id=? AND answered_at IS NULL', (ticket['id'],)
    ).fetchone()
    answered = db.execute(
        'SELECT * FROM questions WHERE ticket_id=? AND answered_at IS NOT NULL '
        'ORDER BY answered_at DESC, id DESC LIMIT 1', (ticket['id'],)
    ).fetchone()
    active = db.execute(
        'SELECT count(*) FROM jobs WHERE ticket_id=? AND ended_at IS NULL', (ticket['id'],)
    ).fetchone()[0]
    dependency = get_ticket(db, ticket['after_id']) if ticket['after_id'] else None
    current_stage = stage(
        ticket, question, active, bool(dependency and dependency['ended_at']), now, answered
    )
    # asks/history 还可在升级前的只读库上运行，不触发迁移。
    if current_stage in ('idle', 'answered', 'review') and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_edges'"
    ).fetchone():
        from .workflow import unmet, active_check
        if active_check(db, ticket['id']):
            current_stage = 'running'
        elif unmet(db, ticket['id']):
            current_stage = 'waiting'
    return {'ticket': ticket, 'question': question, 'answered': answered, 'stage': current_stage}


def setting(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
    return row['value'] if row else None
