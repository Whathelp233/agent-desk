import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('install_watch', ROOT / 'tools/install_watch.py')
install_watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install_watch)


class MacWatchInstallerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home with spaces'
        self.launchctl = self.root / 'fake launchctl'
        self.calls = self.root / 'launchctl calls.jsonl'
        self.loaded = self.root / 'launchctl loaded'
        self._script(self.launchctl, '''import json, os, sys
args = sys.argv[1:]
with open(os.environ['CALLS'], 'a') as stream:
    stream.write(json.dumps(args) + '\\n')
if args[0] == 'print':
    sys.exit(0 if os.path.exists(os.environ['LOADED']) else 1)
if args[0] == 'bootstrap':
    open(os.environ['LOADED'], 'a').close()
if args[0] == 'bootout':
    try:
        os.unlink(os.environ['LOADED'])
    except FileNotFoundError:
        pass
''')

    def _script(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!' + sys.executable + '\n' + body, encoding='utf-8')
        path.chmod(0o755)

    def _env(self, **extra):
        return {
            'HOME': str(self.home),
            'DESK_BIN': str(self.root / 'desk installation' / 'desk'),
            'DESK_HOME': str(self.root / 'desk state with spaces'),
            'PATH': str(self.root / 'tools with spaces'),
            'DESK_LAUNCHCTL': str(self.launchctl),
            'CALLS': str(self.calls),
            'LOADED': str(self.loaded),
            **extra,
        }

    def _run(self, *args, platform='darwin', env=None):
        output = io.StringIO()
        with patch.dict(os.environ, self._env() if env is None else env, clear=True):
            with patch.object(install_watch.sys, 'platform', platform):
                with patch.object(sys, 'argv', ['install_watch.py', *args]):
                    with contextlib.redirect_stdout(output):
                        install_watch.main()
        return output.getvalue()

    @property
    def plist_path(self):
        return self.home / 'Library/LaunchAgents/local.agent-desk.watch.plist'

    def _calls(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_preview_does_not_write_or_call_launchctl(self):
        output = self._run()
        self.assertIn('StartInterval', output)
        self.assertIn('<integer>300</integer>', output)
        self.assertIn(str(self.root / 'desk installation' / 'desk'), output)
        self.assertFalse(self.plist_path.exists())
        self.assertEqual(self._calls(), [])

    def test_apply_is_idempotent_and_preserves_paths_and_environment(self):
        self._run('--apply')
        content = self.plist_path.read_bytes()
        first_mtime = self.plist_path.stat().st_mtime_ns
        config = plistlib.loads(content)
        self.assertEqual(config['Label'], 'local.agent-desk.watch')
        self.assertEqual(config['ProgramArguments'],
                         [str(self.root / 'desk installation' / 'desk'), 'watch'])
        self.assertEqual(config['StartInterval'], 300)
        self.assertEqual(config['EnvironmentVariables']['DESK_HOME'],
                         str(self.root / 'desk state with spaces'))
        self.assertEqual(config['EnvironmentVariables']['PATH'],
                         str(self.root / 'tools with spaces'))

        domain = f'gui/{os.getuid()}'
        service = f'{domain}/local.agent-desk.watch'
        self.assertEqual(self._calls(), [
            ['print', service],
            ['bootstrap', domain, str(self.plist_path)],
        ])

        self._run('--apply')
        self.assertEqual(self.plist_path.read_bytes(), content)
        self.assertEqual(self.plist_path.stat().st_mtime_ns, first_mtime)
        self.assertEqual(self._calls(), [
            ['print', service],
            ['bootstrap', domain, str(self.plist_path)],
            ['print', service],
        ])

    def test_path_lookup_and_desktop_path_with_spaces(self):
        search = self.root / 'PATH directory with spaces'
        self._script(search / 'desk', 'pass\n')
        env = self._env()
        env.pop('DESK_BIN')
        env['PATH'] = str(search)
        output = self._run(env=env)
        config = plistlib.loads(self._extract_plist(output))
        self.assertEqual(config['ProgramArguments'], [str(search / 'desk'), 'watch'])

    def _extract_plist(self, output):
        start = output.index('<?xml')
        end = output.index('</plist>') + len('</plist>')
        return output[start:end].encode('utf-8')

    def test_uninstall_preview_then_apply(self):
        self._run('--apply')
        prior_calls = self._calls()
        output = self._run('--uninstall')
        self.assertIn(str(self.plist_path), output)
        self.assertTrue(self.plist_path.exists())
        self.assertEqual(self._calls(), prior_calls)

        self._run('--uninstall', '--apply')
        self.assertFalse(self.plist_path.exists())
        self.assertFalse(self.loaded.exists())
        service = f'gui/{os.getuid()}/local.agent-desk.watch'
        self.assertEqual(self._calls()[-2:], [['print', service], ['bootout', service]])

    def test_explicit_systemctl_selects_linux_backend_on_darwin(self):
        fake = self.root / 'fake systemctl'
        calls = self.root / 'systemctl calls'
        self._script(fake, '''import os, sys
with open(os.environ['SYSTEMCTL_CALLS'], 'a') as stream:
    stream.write(' '.join(sys.argv[1:]) + '\\n')
''')
        env = self._env(DESK_SYSTEMCTL=str(fake), SYSTEMCTL_CALLS=str(calls))
        self._run('--apply', platform='darwin', env=env)
        directory = self.home / '.config/systemd/user'
        self.assertTrue((directory / 'desk-watch.service').exists())
        self.assertTrue((directory / 'desk-watch.timer').exists())
        self.assertFalse(self.plist_path.exists())
        self.assertEqual(calls.read_text().splitlines(), [
            '--user daemon-reload',
            '--user enable --now desk-watch.timer',
        ])

    def test_systemd_uninstall_preserves_changed_file_and_reloads_after_removal(self):
        fake = self.root / 'fake systemctl'
        calls = self.root / 'systemctl calls'
        self._script(fake, '''import os, sys
with open(os.environ['SYSTEMCTL_CALLS'], 'a') as stream:
    stream.write(' '.join(sys.argv[1:]) + '\\n')
''')
        env = self._env(DESK_SYSTEMCTL=str(fake), SYSTEMCTL_CALLS=str(calls))
        self._run('--apply', platform='linux', env=env)
        directory = self.home / '.config/systemd/user'
        service = directory / 'desk-watch.service'
        timer = directory / 'desk-watch.timer'
        timer.write_text('# manually changed configuration\n', encoding='utf-8')
        calls.unlink()

        output = self._run('--uninstall', '--apply', platform='linux', env=env)
        self.assertFalse(service.exists())
        self.assertEqual(timer.read_text(encoding='utf-8'), '# manually changed configuration\n')
        self.assertIn('保留（内容与本工具生成版本不符', output)
        self.assertEqual(calls.read_text().splitlines(), [
            '--user disable --now desk-watch.timer',
            '--user daemon-reload',
        ])


if __name__ == '__main__':
    unittest.main()
