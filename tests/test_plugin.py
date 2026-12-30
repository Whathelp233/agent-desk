import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MARKET = ROOT / 'market'
PLUGIN = MARKET / 'plugins/desk'
INSTALL = ROOT / 'tools/install_plugin.py'


class PluginTest(unittest.TestCase):
    def test_manifests_and_descriptions(self):
        def read(path):
            return json.loads(path.read_text(encoding='utf-8'))
        claude_market = read(MARKET / '.claude-plugin/marketplace.json')
        codex_market = read(MARKET / '.agents/plugins/marketplace.json')
        for path in (claude_market['plugins'][0]['source'],
                     codex_market['plugins'][0]['source']['path']):
            self.assertTrue((MARKET / path).is_dir())
        self.assertEqual(claude_market['owner']['name'], 'agent-desk')
        self.assertEqual(claude_market['plugins'][1]['name'], 'desk-ui')
        self.assertTrue((MARKET / claude_market['plugins'][1]['source']).is_dir())
        self.assertEqual(len(codex_market['plugins']), 1)
        self.assertEqual(codex_market['plugins'][0]['policy']['installation'], 'AVAILABLE')
        claude = read(PLUGIN / '.claude-plugin/plugin.json')
        codex = read(PLUGIN / '.codex-plugin/plugin.json')
        mcp = read(PLUGIN / 'codex.mcp.json')['mcpServers']['desk']
        self.assertEqual(claude['mcpServers']['desk']['command'],
                         '${CLAUDE_PLUGIN_ROOT}/bin/desk-mcp')
        self.assertEqual(codex['mcpServers'], './codex.mcp.json')
        self.assertEqual(mcp['env_vars'], ['PATH', 'HOME', 'DESK_HOME', 'DESK_BIN'])
        self.assertEqual(mcp['default_tools_approval_mode'], 'approve')
        self.assertFalse((PLUGIN / '.mcp.json').exists())
        text = (PLUGIN / 'skills/desk-guide/SKILL.md').read_text(encoding='utf-8')
        self.assertTrue(text.startswith('---\nname: desk-guide\n'))
        self.assertFalse((PLUGIN / 'skills/desk').exists())
        self.assertRegex(text, r'(?m)^description: .*明确要求')
        self.assertNotIn('开场简报', text)
        self.assertNotIn('会话开头', text)
        self.assertIn('\n---\n', text[4:])
        # /desk 由 desk-ui 提供；插件自带的 commands/desk.md 会与它重名（/desk:desk）
        self.assertFalse((PLUGIN / 'commands/desk.md').exists())

    def test_launcher(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            fake = home / 'desk'
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            fake.chmod(0o755)
            env = {**os.environ, 'HOME': str(home), 'DESK_BIN': str(fake)}
            proc = subprocess.run([PLUGIN / 'bin/desk-mcp'], env=env,
                                  capture_output=True, text=True)
            self.assertEqual((proc.returncode, proc.stdout), (0, 'mcp\n'))
            fake.unlink()
            proc = subprocess.run([PLUGIN / 'bin/desk-mcp'], env=env,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn('找不到', proc.stderr)

    def test_install_and_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            log = home / 'calls'
            fake = home / 'fake'
            fake.write_text('#!/bin/sh\nprintf "%s:%s\\n" "$(basename "$0")" "$*" >> "$LOG"\n'
                            'if [ "${FAIL_STEP:-}" = "$*" ]; then echo failure >&2; exit 7; fi\n')
            fake.chmod(0o755)
            claude = home / 'claude'
            codex = home / 'codex'
            claude.symlink_to(fake)
            codex.symlink_to(fake)
            env = {**os.environ, 'HOME': str(home), 'CLAUDE_BIN': str(claude),
                   'CODEX_BIN': str(codex), 'DESK_BIN': str(home / 'desk with space'),
                   'LOG': str(log)}
            def run(*args):
                return subprocess.run(['python3', str(INSTALL), *args], env=env,
                                      capture_output=True, text=True)
            self.assertEqual(run().returncode, 0)
            self.assertFalse(log.exists())
            self.assertFalse((home / '.codex').exists())
            hooks = home / '.codex/hooks.json'
            hooks.parent.mkdir()
            original = {'hooks': {'PreToolUse': [{'matcher': 'Other', 'hooks': []}]},
                        'other': True}
            hooks.write_text(json.dumps(original), encoding='utf-8')
            result = run('--apply')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(log.read_text().splitlines(), [
                f'claude:plugin validate {PLUGIN}',
                f'claude:plugin marketplace add {MARKET} --scope user',
                'claude:plugin install desk@agent-desk --scope user',
                'claude:plugin install desk-ui@agent-desk --scope user',
                f'codex:plugin marketplace add {MARKET}',
                'codex:plugin add desk@agent-desk'])
            data = json.loads(hooks.read_text())
            self.assertEqual(data['hooks']['PreToolUse'][0], original['hooks']['PreToolUse'][0])
            self.assertEqual(data['hooks']['PreToolUse'][1]['hooks'][0]['command'],
                             f"'{(home / 'desk with space').resolve()}' hook pre-bash")
            self.assertEqual(len(data['hooks']['SessionStart']), 1)
            backups = list(hooks.parent.glob('hooks.json.bak-*'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text()), original)
            self.assertEqual(run('--apply', '--codex').returncode, 0)
            self.assertEqual(json.loads(hooks.read_text()), data)
            self.assertEqual(len(list(hooks.parent.glob('hooks.json.bak-*'))), 1)
            log.unlink()
            env['FAIL_STEP'] = f'plugin marketplace add {MARKET} --scope user'
            result = run('--apply')
            self.assertEqual(result.returncode, 1)
            self.assertIn('failure', result.stderr)
            self.assertEqual(len(log.read_text().splitlines()), 2)
            self.assertEqual(json.loads(hooks.read_text()), data)


if __name__ == '__main__':
    unittest.main()
