from contextlib import closing
import json
import os
import sqlite3
import test_run


class SyncStateTest(test_run.RunTest):
    def test_bus_failure_deduplicated_per_job(self):
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        self.script('systemctl', "import sys\nprint('Failed to connect to bus', file=sys.stderr)\nsys.exit(1)\n")
        self.desk('watch')
        self.desk('watch')
        self.assertEqual(self.query('select ended_at from jobs'), [(None,)])
        self.assertEqual(self.query("select count(*) from events where kind='sync-unknown'"), [(1,)])
        self.assertFalse((self.root / 'notification').exists())
        self.env['DESK_NOW'] = '2026-11-25T13:00:00+00:00'
        self.desk('watch')
        self.assertEqual(self.query("select count(*) from events where kind='sync-unknown'"), [(2,)])

    def test_inactive_states_and_restore(self):
        for state in ('not-found', 'inactive', 'failed'):
            with self.subTest(state=state):
                self.desk('run', self.ident, '--no-wait', '--', 'true')
                if state == 'not-found':
                    self.script('systemctl', "import sys\nprint('LoadState=not-found')\nsys.exit(1)\n")
                else:
                    self.script('systemctl', f"print('LoadState=loaded\\nActiveState={state}')\n")
                self.assertIn('丢失 1 件', self.desk('watch'))
                self.assertIsNotNone(self.query('select ended_at from jobs order by id desc')[0][0])
                self.script('systemctl', "print('LoadState=loaded\\nActiveState=active')\n")
                self.desk('watch')
                self.assertIsNone(self.query('select ended_at from jobs order by id desc')[0][0])
                self.assertIn(('job-found',), self.query('select kind from events'))
                # Finish this job so the next subtest has only one running job.
                with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
                    db.execute('update jobs set ended_at=?, exit_code=0 where ended_at is null',
                               ('2026-11-25T12:00:00+00:00',))

    def test_recovery_cutoff(self):
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute('update jobs set ended_at=?', ('2026-11-24T11:59:59+00:00',))
        self.desk('watch')
        self.assertIsNotNone(self.query('select ended_at from jobs')[0][0])

    def test_session_environment_for_both_commands(self):
        runtime = self.root / 'runtime' / str(os.getuid())
        runtime.mkdir(parents=True)
        (runtime / 'bus').touch()
        self.env['DESK_RUNTIME_ROOT'] = str(runtime.parent)
        self.env.pop('XDG_RUNTIME_DIR', None)
        self.env.pop('DBUS_SESSION_BUS_ADDRESS', None)
        capture = "import json, os\nwith open(os.environ['CAPTURE'], 'a') as f:\n    f.write(json.dumps([os.environ.get('XDG_RUNTIME_DIR'), os.environ.get('DBUS_SESSION_BUS_ADDRESS')]) + '\\n')\n"
        self.env['CAPTURE'] = str(self.root / 'env')
        self.script('systemctl', capture + "print('LoadState=loaded\\nActiveState=inactive')\n")
        self.script('notify', capture)
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        self.desk('watch')
        values = [json.loads(line) for line in (self.root / 'env').read_text().splitlines()]
        self.assertEqual(values, [[str(runtime), 'unix:path=' + str(runtime / 'bus')]] * 2)
        self.assertNotIn('XDG_RUNTIME_DIR', self.env)
        self.assertNotIn('DBUS_SESSION_BUS_ADDRESS', self.env)

    def test_nonzero_with_active_state_and_launcher_failure(self):
        self.script('systemd-run', 'import sys\nsys.exit(1)\n')
        self.script('systemctl', "import sys\nprint('LoadState=loaded\\n"
                    "ActiveState=activating')\nsys.exit(1)\n")
        self.desk('run', self.ident, '--', 'true', code=1)
        self.assertEqual(self.query('select ended_at from jobs'), [(None,)])
        self.assertEqual(self.query("select count(*) from events where kind='sync-unknown'"), [(0,)])

    def test_timeout_is_unknown(self):
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        self.script('systemctl', 'import time\ntime.sleep(4)\n')
        self.desk('watch')
        self.assertEqual(self.query('select ended_at from jobs'), [(None,)])
        self.assertEqual(self.query("select count(*) from events where kind='sync-unknown'"), [(1,)])
        self.assertFalse((self.root / 'notification').exists())
