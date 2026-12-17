import json
import unittest
from datetime import datetime, timedelta, timezone

from desk.holds import check_command
from desk.model import stamp


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 25, tzinfo=timezone.utc)
        self.hold = {
            'id': 'no-car', 'name': '车',
            'hosts_json': json.dumps([
                '192.0.2.10', '192.0.2.11', '192.0.2.12',
                '192.0.2.13', 'example-gateway',
            ]),
            'reason': '禁止', 'lifted_until': None, 'lifted_forever': 0,
        }

    def test_ssh_commands_and_host_boundaries(self):
        blocked = [
            'ssh demo@192.0.2.10',
            'scp a 192.0.2.10:/tmp',
            'rsync -e ssh x example-gateway:/y',
            'sshpass -p x ssh demo@192.0.2.11 ls',
            '/usr/bin/ssh 192.0.2.12',
            'llssh node6 --host 192.0.2.10',
            "cd x && ssh 192.0.2.13 'ls'",
            "bash -c 'ssh demo@192.0.2.10 ls'",
            'timeout 10 bash -lc "ssh demo@192.0.2.10 \'ros2 topic list\'"',
            'echo 192.0.2.10 | xargs -I{} ssh {} ls',
            'env FOO=1 ssh 192.0.2.10',
            'sudo -u demo ssh 192.0.2.10',
            "ssh-agent bash -c 'ssh 192.0.2.10'",
        ]
        allowed = [
            'ping 192.0.2.10', 'ssh 192.0.2.101', 'ssh 1192.0.2.10',
            'echo ssh', 'cat ~/.ssh/config | grep 192.0.2.10',
            'ssh-keygen -R 192.0.2.10', 'git push ssh://git@github.com/x',
        ]
        for command in blocked:
            with self.subTest(command=command):
                self.assertIsNotNone(check_command(command, [self.hold], self.now))
        for command in allowed:
            with self.subTest(command=command):
                self.assertIsNone(check_command(command, [self.hold], self.now))

    def test_temporary_and_permanent_lifts(self):
        self.hold['lifted_until'] = stamp(self.now + timedelta(hours=2))
        self.assertIsNone(check_command('ssh 192.0.2.10', [self.hold], self.now))
        self.assertIsNotNone(check_command(
            'ssh 192.0.2.10', [self.hold], self.now + timedelta(hours=2)
        ))
        self.hold['lifted_forever'] = 1
        self.assertIsNone(check_command(
            'ssh 192.0.2.10', [self.hold], self.now + timedelta(days=1)
        ))

    def test_llssh_python_entry_and_similar_filenames(self):
        self.hold['hosts_json'] = json.dumps(['node-6', 'node-8'])
        blocked = [
            'python3 ~/example/tools/llssh.py run node-6 status',
            '/home/example/example/tools/llssh.py plan node-8 status',
        ]
        allowed = [
            'python3 llssh_helper.py node-6',
            'python3 test_llssh_core.py',
            'python3 ssh.py node-6',
        ]
        for command in blocked:
            with self.subTest(command=command):
                self.assertIsNotNone(check_command(command, [self.hold], self.now))
        for command in allowed:
            with self.subTest(command=command):
                self.assertIsNone(check_command(command, [self.hold], self.now))

    def test_self_protection_and_read_only_commands(self):
        blocked = [
            'desk hold lift no-car',
            "bash -c 'desk hold lift no-car'",
            '~/agent-desk/bin/desk hold lift no-car',
            "sqlite3 ~/agent-desk/state/desk.db 'delete from holds'",
            'python3 -c "import sqlite3;sqlite3.connect('
            "'/home/example/agent-desk/state/desk.db').execute('delete from holds')\"",
            'rm $DESK_HOME/desk.db', 'mv desk.db backup', 'truncate -s 0 desk.db',
            'shred desk.db', 'echo text > desk.db',
        ]
        allowed = [
            "sqlite3 ~/agent-desk/state/desk.db 'select * from holds'",
            'cat ~/agent-desk/state/desk.db',
            'cat desk.db > copy.txt', 'rm other-file; cat desk.db',
            'desk hold on h', 'desk hold add h --name x --host y --reason z',
        ]
        for command in blocked:
            with self.subTest(command=command):
                self.assertEqual(check_command(command, [self.hold], self.now).id, 'self-protect')
        for command in allowed:
            with self.subTest(command=command):
                self.assertIsNone(check_command(command, [self.hold], self.now))
