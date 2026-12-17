import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from desk.memlint import archive_candidates, lint_file

BIN = str(Path(__file__).resolve().parents[1] / 'bin/desk')
HEADER = '---\nname: example\ndescription: fact\nmetadata:\n  type: feedback\n---\n'


class MemlintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.memory = self.root / '.claude/projects/x/memory'
        self.memory.mkdir(parents=True)
        self.path = self.memory / 'entry.md'
        self.env = dict(os.environ, DESK_HOME=str(self.root / 'state'),
                        DESK_NOW='2026-11-25T12:00:00+00:00')

    def call(self, *args, raw='', code=0):
        result = subprocess.run([sys.executable, BIN, *map(str, args)], input=raw,
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout.strip()

    def test_frontmatter(self):
        self.assertEqual(lint_file(self.path, HEADER + '事实'), [])
        extra = HEADER.replace('  type:', '  node_type: memory\n  type:')
        self.assertEqual(lint_file(self.path, extra + '事实'), [])
        issues = lint_file(self.path, HEADER.replace('name: example\n', '')
                           .replace('type: feedback', 'type: bad'))
        self.assertEqual(len(issues), 2)
        self.assertIn('name', issues[0])
        self.assertIn('type', issues[1])
        self.assertTrue(lint_file(self.path, 'no frontmatter'))
        self.assertTrue(lint_file(self.path, HEADER.replace('  type:', 'type:')))

    def test_boundaries_and_words(self):
        self.assertEqual(lint_file(self.path, HEADER + 'a' * 2048), [])
        self.assertIn('正文 2049 字节，超过 2 KB', lint_file(self.path, HEADER + 'a' * 2049))
        self.assertEqual(lint_file(self.path, HEADER + 'x\n' * 15), [])
        self.assertIn('正文 16 行，超过 15 行', lint_file(self.path, HEADER + 'x\n' * 16))
        self.assertEqual(lint_file(self.path, HEADER + 'abcdef0 1234567a 1234567 deadbee'), [])
        self.assertIn('含 3 个疑似提交号（进度应写 desk）', lint_file(
            self.path, HEADER + 'abcdef0 1234567a abc1234 1234567 deadbee'))
        dates = '2026-01-01 2-02 03-03 04-04'
        self.assertEqual(lint_file(self.path, HEADER + ' '.join(dates.split()[:3])), [])
        self.assertIn('含 4 个日期（像工作日记）', lint_file(self.path, HEADER + dates))
        issues = lint_file(self.path, HEADER + '待办 待办 下一步 下一步')
        self.assertEqual(len(issues), 2)

    def test_index(self):
        index = self.memory / 'MEMORY.md'
        (self.memory / 'ok.md').write_text('ok')
        issues = lint_file(index, 'x' * 4097 + '\n[ok](ok.md) [bad](missing.md)')
        self.assertTrue(any('超过 4 KB' in issue for issue in issues))
        self.assertIn('索引第 1 行 4097 字符，超过 150', issues)
        self.assertIn('索引第 2 行链接的 missing.md 不存在', issues)
        self.assertEqual(len(issues), 3)

    def test_archive(self):
        now = datetime(2026, 11, 25, tzinfo=timezone.utc)
        old = self.memory / 'old.md'
        new = self.memory / 'new.md'
        other = self.memory / 'other.md'
        index = self.memory / 'MEMORY.md'
        for path in (old, new, other, index):
            path.write_text(HEADER.replace('feedback', 'project'), encoding='utf-8')
        other.write_text(HEADER, encoding='utf-8')
        for path in (old, other, index):
            ts = (now - timedelta(days=31)).timestamp()
            os.utime(path, (ts, ts))
        ts = (now - timedelta(days=30)).timestamp()
        os.utime(new, (ts, ts))
        self.assertEqual(archive_candidates([old, new, other, index], now), [old])

    def test_cli_lint(self):
        self.path.write_text(HEADER, encoding='utf-8')
        self.assertEqual(self.call('memory-lint', self.path), '通过')
        self.path.write_text(HEADER + '待办', encoding='utf-8')
        self.assertIn('待办', self.call('memory-lint', self.path, code=1))
        self.call('memory-lint', self.path, self.memory / 'missing.md', code=4)

    def test_check_missing_root_fails(self):
        self.call('memory-check', '--root', self.root / 'missing',
                  '--report-dir', self.root / 'reports', code=2)

    def test_check_and_reuse(self):
        self.path.write_text(HEADER + '待办', encoding='utf-8')
        report_dir = self.root / 'reports'
        args = ('memory-check', '--root', self.root / '.claude/projects',
                '--report-dir', report_dir)
        out = self.call(*args)
        report = report_dir / '2026-11-25.md'
        self.assertIn(str(report), out)
        content = report.read_text(encoding='utf-8')
        for value in ('总条数：1', '索引 0 字节', '待办', '本次没有移动任何文件'):
            self.assertIn(value, content)
        db = sqlite3.connect(self.root / 'state/desk.db')
        self.addCleanup(db.close)
        ticket = db.execute('select id,project,dir from tickets').fetchone()
        self.assertEqual(ticket[1:], ('agent-desk', str(Path(BIN).parents[1])))
        self.assertEqual(db.execute('select rec from questions').fetchone()[0], '照做')
        self.assertIn('1 个文件有问题', db.execute('select text from questions').fetchone()[0])
        self.call(*args)
        self.assertEqual(db.execute('select count(*) from tickets').fetchone()[0], 1)
        questions = db.execute('select answer from questions order by id').fetchall()
        self.assertEqual(questions, [('(被新问题替换)',), (None,)])
        self.path.write_text(HEADER, encoding='utf-8')
        self.assertIn('memory 体检通过', self.call(*args))
        self.assertEqual(db.execute('select count(*) from tickets').fetchone()[0], 1)

    def test_check_clean_and_candidate(self):
        self.path.write_text(HEADER, encoding='utf-8')
        args = ('memory-check', '--root', self.root / '.claude/projects',
                '--report-dir', self.root / 'reports')
        self.assertIn('memory 体检通过', self.call(*args))
        db = sqlite3.connect(self.root / 'state/desk.db')
        self.addCleanup(db.close)
        self.assertEqual(db.execute('select count(*) from tickets').fetchone()[0], 0)
        self.path.write_text(HEADER.replace('feedback', 'project'), encoding='utf-8')
        ts = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
        os.utime(self.path, (ts, ts))
        self.call(*args)
        self.assertTrue(self.path.exists())
        self.assertIn(str(self.path), (self.root / 'reports/2026-11-25.md').read_text())
        self.assertIn('0 个文件有问题', db.execute('select text from questions').fetchone()[0])

    def test_post_write(self):
        self.path.write_text(HEADER + '待办', encoding='utf-8')
        def raw(path, tool='Write'):
            return json.dumps({'tool_name': tool, 'tool_input': {'file_path': str(path)}})
        self.assertEqual(self.call('hook', 'post-write', raw=raw(self.root / 'outside.md')), '')
        self.assertEqual(self.call('hook', 'post-write', raw=raw(self.path, 'Read')), '')
        for tool in ('Write', 'Edit', 'MultiEdit'):
            result = json.loads(self.call('hook', 'post-write', raw=raw(self.path, tool)))
            self.assertEqual(result['decision'], 'block')
            self.assertIn('待办', result['reason'])
        self.path.write_text(HEADER, encoding='utf-8')
        self.assertEqual(self.call('hook', 'post-write', raw=raw(self.path)), '')
        self.assertEqual(self.call('hook', 'post-write', raw='{'), '')
        self.assertTrue((self.root / 'state/hook-errors.log').read_text().strip())
