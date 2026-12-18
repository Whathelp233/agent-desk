from contextlib import closing
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from desk.jobs import acquire_lock, lock_holders

from test_run import BIN, RunTest


class LockTest(RunTest):
    def setUp(self):
        super().setUp()
        self.env['DESK_LOCK_POLL_S'] = '0.05'
        self.env.pop('DESK_JOB_ID', None)
        self.step_number = 0

    def wait_for(self, predicate, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return
            time.sleep(0.02)
        self.fail('等待任务状态超时')

    def launch(self, *locks):
        args = []
        for lock in locks:
            args += ['--lock', lock]
        self.desk('run', self.ident, '--no-wait', *args, '--', 'true')
        job_id = self.query('select max(id) from jobs')[0][0]
        marker = self.root / f'release-{job_id}'
        code = ('import pathlib,time; p=pathlib.Path(' + repr(str(marker)) + '); '
                'exec("while not p.exists():\\n time.sleep(0.02)")')
        process = subprocess.Popen([sys.executable, BIN, 'job-exec', str(job_id), '--',
                                    sys.executable, '-c', code], env=self.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def cleanup():
            if process.poll() is None:
                process.kill()
            process.wait()
        self.addCleanup(cleanup)
        return job_id, marker, process

    def waiting(self, job_id):
        return self.query(f'select waiting_lock from jobs where id={job_id}')[0][0]

    def acquired(self, job_id):
        return bool(self.query("select id from events where kind='lock-acquired' "
                               f"and text='{job_id}'"))

    def test_job_exec_cannot_replay(self):
        job, release, process = self.launch('sim')
        self.wait_for(lambda: self.acquired(job))
        replay = ('job-exec', str(job), '--', 'touch', str(self.root / 'duplicate'))
        self.desk(*replay, code=3)
        release.touch()
        self.assertEqual(process.wait(timeout=5), 0)
        self.desk(*replay, code=3)
        self.assertFalse((self.root / 'duplicate').exists())

    def test_single_slot_queue_and_status(self):
        first, release, p1 = self.launch('container')
        self.wait_for(lambda: self.acquired(first))
        second, release2, p2 = self.launch('container')
        self.wait_for(lambda: self.waiting(second) == 'container')
        import sqlite3
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute("update events set ts='2026-11-25T12:59:00+00:00' "
                       "where kind='lock-acquired' and text=?", (str(first),))
        self.env['DESK_NOW'] = '2026-11-25T13:00:00+00:00'
        state = json.loads(self.desk('status', '--json'))
        self.assertEqual(state['queued'], [{'ticket': self.ident, 'title': '测试标题',
                                            'name': 'true', 'lock': 'container', 'minutes': 60,
                                            'since': '2026-11-25T12:00:00+00:00',
                                            'held_by': [{'job': first, 'ticket': self.ident,
                                                         'title': '测试标题', 'name': 'true',
                                                         'pid': p1.pid,
                                                         'since': '2026-11-25T12:00:00+00:00',
                                                         'minutes': 60, 'step': False}]}])
        self.assertEqual(len(state['running']), 1)
        self.assertEqual(state['stalled'], [])
        self.assertIn('卡住 0 件', self.desk('watch'))
        self.assertIn('排队中 1 件', self.desk('status'))
        self.assertIn(f'（等 container，被 {self.ident}「测试标题」的 true 占着 60 分钟）',
                      self.desk('status'))
        self.assertIn('排队中（container）', self.desk('jobs'))
        self.assertIn('等待资源 container', (Path(self.query(
            f'select log_dir from jobs where id={second}')[0][0]) / 'out.log').read_text())
        release.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(lambda: self.acquired(second))
        self.assertIsNone(self.waiting(second))
        release2.touch()
        self.assertEqual(p2.wait(timeout=3), 0)

    def test_two_slots(self):
        first, release1, p1 = self.launch('gpu:2')
        self.wait_for(lambda: self.acquired(first))
        second, release2, p2 = self.launch('gpu:2')
        self.wait_for(lambda: self.acquired(second))
        third, release3, p3 = self.launch('gpu:2')
        self.wait_for(lambda: self.waiting(third) == 'gpu')
        release1.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(lambda: self.acquired(third), timeout=7)
        self.assertIsNone(self.waiting(third))
        release2.touch()
        release3.touch()
        self.assertEqual(p2.wait(timeout=3), 0)
        self.assertEqual(p3.wait(timeout=3), 0)

    def test_sorted_locks_and_validation(self):
        directory = self.root / 'state' / 'locks'
        directory.mkdir(exist_ok=True)
        with (directory / 'a.0.lock').open('w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            job, release, process = self.launch('z', 'a')
            self.wait_for(lambda: self.waiting(job) == 'a')
            self.assertFalse((directory / 'z.0.lock').exists())
            self.assertEqual(json.loads(self.query('select locks from jobs')[0][0]), ['z', 'a'])
            fcntl.flock(held, fcntl.LOCK_UN)
            self.wait_for(lambda: self.acquired(job))
            release.touch()
            self.assertEqual(process.wait(timeout=3), 0)
        for value in ('../bad', 'gpu:0', 'gpu:abc', 'gpu:1:2'):
            self.desk('run', self.ident, '--lock', value, '--', 'true', code=2)
        self.desk('run', self.ident, '--lock', 'gpu', '--lock', 'gpu:2', '--', 'true', code=2)

    def test_migration_and_brief(self):
        import sqlite3
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            for column in ('locks', 'waiting_lock', 'notify_success'):
                db.execute(f'alter table jobs drop column {column}')
        self.desk('run', self.ident, '--', 'true')
        self.desk('run', self.ident, '--', sys.executable, '-c', 'exit(3)', code=3)
        self.assertIn('新结束 2 个（成功 1，失败 1）', self.desk('brief'))

    def spawn_step(self, spec, job=None):
        self.step_number += 1
        started = self.root / f'step-started-{self.step_number}'
        release = self.root / f'step-release-{self.step_number}'
        error = self.root / f'step-stderr-{self.step_number}'
        code = (f'from pathlib import Path; import time; Path({str(started)!r}).touch(); '
                f'p=Path({str(release)!r}); '
                'exec("while not p.exists():\\n time.sleep(0.02)")')
        env = self.env.copy()
        if job is not None:
            env['DESK_JOB_ID'] = str(job)
        with error.open('w') as log:
            process = subprocess.Popen([sys.executable, BIN, 'lock', spec, '--',
                                        sys.executable, '-c', code], env=env,
                                       stdout=subprocess.DEVNULL, stderr=log)
        def cleanup():
            release.touch()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.addCleanup(cleanup)
        return started, release, process, error

    def holder(self, name, slot=0):
        path = self.root / 'state/locks' / f'{name}.{slot}.holder'
        return json.loads(path.read_text()) if path.exists() else None

    def test_step_blocks_and_prompt_once(self):
        first, release, holder_process = self.launch('sim')
        self.wait_for(lambda: self.acquired(first))
        before = self.query('select * from jobs')
        events = self.query('select * from events')
        started, step_release, process, error = self.spawn_step('sim')
        self.wait_for(lambda: '等待资源 sim' in error.read_text())
        self.assertFalse(started.exists())
        self.assertIsNone(process.poll())
        release.touch()
        self.assertEqual(holder_process.wait(timeout=3), 0)
        self.wait_for(started.exists)
        self.assertEqual(error.read_text(), '等待资源 sim\n')
        holder = self.holder('sim')
        self.assertEqual(set(holder), {'pid', 'since', 'job', 'ticket', 'job_name',
                                       'step', 'command'})
        self.assertEqual(holder['pid'], process.pid)
        self.assertEqual(holder['since'], self.env['DESK_NOW'])
        self.assertIsNone(holder['job'])
        self.assertIsNone(holder['ticket'])
        self.assertIsNone(holder['job_name'])
        self.assertTrue(holder['step'])
        self.assertTrue(holder['command'].startswith(sys.executable))
        self.assertEqual(len(holder['command']), 120)
        step_release.touch()
        self.assertEqual(process.wait(timeout=3), 0)
        self.assertIsNone(self.holder('sim'))
        # 单步锁自身不新增任务或事件，原任务结束只更新原来那一行。
        self.assertEqual(len(self.query('select * from jobs')), len(before))
        new_events = self.query('select kind from events where id>' + str(events[-1][0]))
        self.assertEqual(new_events, [('job-end',)])

    def test_step_outside_job_does_not_create_database(self):
        self.env['DESK_HOME'] = str(self.root / 'standalone')
        self.desk('lock', 'sim', '--', 'true')
        self.assertFalse((self.root / 'standalone/desk.db').exists())
        self.assertEqual(list((self.root / 'standalone/locks').glob('*.holder')), [])

    def test_step_exit_codes_validation_and_poll(self):
        self.desk('lock', 'sim', '--', sys.executable, '-c', 'exit(7)', code=7)
        self.desk('lock', 'sim', '--', '/nonexistent/command', code=127)
        self.assertIsNone(self.holder('sim'))
        self.assertEqual(self.query('select count(*) from jobs'), [(0,)])
        for value in ('../bad', 'sim:0', 'sim:abc', 'sim:1:2'):
            self.desk('lock', value, '--', 'true', code=2)
        self.desk('lock', 'sim', code=2)
        for value in ('0', '-1', 'nan', 'inf'):
            self.env['DESK_LOCK_POLL_S'] = value
            result = subprocess.run([sys.executable, BIN, 'lock', 'sim', '--', 'true'],
                                    env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('DESK_LOCK_POLL_S', result.stderr)
            self.desk('run', self.ident, '--lock', 'sim', '--', 'true', code=2)
            self.assertEqual(self.query('select count(*) from jobs'), [(0,)])
        self.env['DESK_LOCK_POLL_S'] = '0.05'

    def test_step_two_slots_shared_with_run(self):
        started1, release1, p1, _ = self.spawn_step('sim:2')
        started2, release2, p2, _ = self.spawn_step('sim:2')
        self.wait_for(lambda: started1.exists() and started2.exists())
        self.assertEqual({self.holder('sim', slot)['pid'] for slot in range(2)},
                         {p1.pid, p2.pid})
        job, release3, p3 = self.launch('sim:2')
        self.wait_for(lambda: self.waiting(job) == 'sim')
        self.assertFalse(self.acquired(job))
        state = json.loads(self.desk('status', '--json'))['queued'][0]
        self.assertEqual({h['pid'] for h in state['held_by']}, {p1.pid, p2.pid})
        text = self.desk('status')
        self.assertIn(f'被进程 {p1.pid} 占着 0 分钟', text)
        self.assertIn(f'被进程 {p2.pid} 占着 0 分钟', text)
        self.assertIn(' 分钟、被进程 ', text)
        release1.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(lambda: self.acquired(job))
        release2.touch()
        release3.touch()
        self.assertEqual(p2.wait(timeout=3), 0)
        self.assertEqual(p3.wait(timeout=3), 0)
        self.assertEqual(list((self.root / 'state/locks').glob('*.holder')), [])

    def test_step_same_job_lock_and_other_job_lock(self):
        marker = self.root / 'ran'
        nested = [sys.executable, BIN, 'lock', 'sim', '--', sys.executable, '-c',
                  f'from pathlib import Path; Path({str(marker)!r}).touch()']
        # 用超时让自锁回归能明确失败，不无限挂住测试。
        result = subprocess.run([sys.executable, BIN, 'run', self.ident, '--lock', 'sim',
                                 '--', *nested], env=self.env, capture_output=True,
                                text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists())
        self.assertEqual(self.query("select text from events where kind='lock-wait'"),
                         [('1',)])
        marker.unlink()
        self.desk('run', self.ident, '--lock', 'container', '--', *nested, code=2)
        self.assertFalse(marker.exists())
        log = Path(self.query('select log_dir from jobs order by id desc')[0][0]) / 'out.log'
        self.assertIn('任务已持有 container，单步锁只能在不持锁的任务里用，'
                      '或把所有锁都写到 desk run --lock 上', log.read_text())

    def test_step_job_waiting_events_and_holder(self):
        directory = self.root / 'state/locks'
        directory.mkdir(exist_ok=True)
        self.desk('run', self.ident, '--name', 'steps', '--no-wait', '--', 'true')
        job = self.query('select max(id) from jobs')[0][0]
        with (directory / 'sim.0.lock').open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            started, release, process, _ = self.spawn_step('sim', job)
            self.wait_for(lambda: self.waiting(job) == 'sim')
            queued = json.loads(self.desk('status', '--json'))['queued'][0]
            self.assertEqual(queued['held_by'], [])
            self.assertEqual(queued['since'], self.env['DESK_NOW'])
            self.assertIn('测试标题（等 sim）', self.desk('status'))
            self.assertFalse(started.exists())
            fcntl.flock(held, fcntl.LOCK_UN)
            self.wait_for(started.exists)
            self.assertIsNone(self.waiting(job))
            holder = self.holder('sim')
            self.assertEqual(holder['job'], job)
            self.assertEqual(holder['ticket'], self.ident)
            self.assertEqual(holder['job_name'], 'steps')
            self.assertTrue(holder['step'])
            release.touch()
            self.assertEqual(process.wait(timeout=3), 0)
        self.assertIsNone(self.holder('sim'))
        self.assertEqual(self.query("select kind,text from events where kind like 'lock-%'"),
                         [('lock-wait', f'{job} sim 单步'),
                          ('lock-acquired', f'{job} sim 单步'),
                          ('lock-released', f'{job} sim 单步')])

    def test_run_holder_and_stale_files(self):
        job, release, process = self.launch('sim')
        self.wait_for(lambda: self.acquired(job))
        holder = self.holder('sim')
        self.assertEqual(holder['pid'], process.pid)
        self.assertEqual(holder['job'], job)
        self.assertEqual(holder['ticket'], self.ident)
        self.assertEqual(holder['job_name'], 'true')
        self.assertFalse(holder['step'])
        release.touch()
        self.assertEqual(process.wait(timeout=3), 0)
        self.assertIsNone(self.holder('sim'))
        path = self.root / 'state/locks/sim.0.holder'
        # wait() 已回收的真实进程，其 PID 不再存在。
        path.write_text(json.dumps(holder))
        with patch.dict(os.environ, self.env):
            self.assertEqual(lock_holders('sim'), [])
            path.write_text('{坏 JSON')
            self.assertEqual(lock_holders('sim'), [])
            path.write_text('{"pid": 1}')
            self.assertEqual(lock_holders('sim'), [])
            path.unlink()
            self.assertEqual(lock_holders('sim'), [])

    def write_capacity(self, text):
        path = self.root / 'state/locks/capacity.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        return path

    def test_global_capacity_shared_by_steps_and_run(self):
        self.write_capacity('{"sim": 2}')
        started1, release1, p1, _ = self.spawn_step('sim')
        started2, release2, p2, _ = self.spawn_step('sim')
        self.wait_for(lambda: started1.exists() and started2.exists())
        started3, release3, p3, error3 = self.spawn_step('sim')
        self.wait_for(lambda: '等待资源 sim' in error3.read_text())
        time.sleep(0.15)
        self.assertFalse(started3.exists())
        self.assertIsNone(p3.poll())
        release2.touch()
        self.assertEqual(p2.wait(timeout=3), 0)
        self.wait_for(started3.exists)
        job, release4, p4 = self.launch('sim')
        self.wait_for(lambda: self.waiting(job) == 'sim')
        self.assertFalse(self.acquired(job))
        release1.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(lambda: self.acquired(job))
        release3.touch()
        release4.touch()
        self.assertEqual(p3.wait(timeout=3), 0)
        self.assertEqual(p4.wait(timeout=3), 0)

    def test_missing_capacity_defaults_to_one_for_steps(self):
        started1, release1, p1, _ = self.spawn_step('sim')
        self.wait_for(started1.exists)
        started2, release2, p2, error2 = self.spawn_step('sim')
        self.wait_for(lambda: '等待资源 sim' in error2.read_text())
        time.sleep(0.15)
        self.assertFalse(started2.exists())
        self.assertIsNone(p2.poll())
        release1.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(started2.exists)
        release2.touch()
        self.assertEqual(p2.wait(timeout=3), 0)

    def test_explicit_capacity_overrides_global_in_both_directions(self):
        self.write_capacity('{"sim": 1}')
        started1, release1, p1, _ = self.spawn_step('sim')
        self.wait_for(started1.exists)
        started2, release2, p2, _ = self.spawn_step('sim:2')
        self.wait_for(started2.exists)
        self.assertEqual(self.holder('sim', 1)['pid'], p2.pid)
        self.desk('capacity', 'sim', '4')
        started3, release3, p3, error3 = self.spawn_step('sim:1')
        self.wait_for(lambda: '等待资源 sim' in error3.read_text())
        time.sleep(0.15)
        self.assertFalse(started3.exists())
        release1.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(started3.exists)
        release2.touch()
        release3.touch()
        self.assertEqual(p2.wait(timeout=3), 0)
        self.assertEqual(p3.wait(timeout=3), 0)

    def test_invalid_capacity_rejected_with_path_and_format(self):
        for text in ('{broken', '[]', 'null', '{"sim": 0}', '{"sim": -1}',
                     '{"sim": 1.5}', '{"sim": true}', '{"sim": "2"}',
                     '{"sim": null}', '{"sim": NaN}', '{"../sim": 2}'):
            with self.subTest(text=text):
                path = self.write_capacity(text)
                for args in (('lock', 'sim', '--', 'true'),
                             ('lock', 'sim:2', '--', 'true'),
                             ('run', self.ident, '--lock', 'sim', '--', 'true'),
                             ('capacity',), ('capacity', 'sim', '2'),
                             ('capacity', 'sim', '--reset')):
                    result = subprocess.run([sys.executable, BIN, *args],
                                            env=self.env, capture_output=True,
                                            text=True, timeout=3)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(str(path), result.stderr)
                    self.assertIn('JSON', result.stderr)
                    self.assertIn('正整数', result.stderr)
                self.assertEqual(self.query('select count(*) from jobs'), [(0,)])

    def test_capacity_change_unblocks_on_next_poll(self):
        self.write_capacity('{"sim": 1}')
        started1, release1, p1, _ = self.spawn_step('sim')
        self.wait_for(started1.exists)
        started2, release2, p2, error2 = self.spawn_step('sim')
        self.wait_for(lambda: '等待资源 sim' in error2.read_text())
        time.sleep(0.1)
        self.assertFalse(started2.exists())
        self.desk('capacity', 'sim', '2')
        self.wait_for(started2.exists, timeout=0.8)
        self.assertIsNone(p1.poll())
        release1.touch()
        release2.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.assertEqual(p2.wait(timeout=3), 0)

    def test_capacity_read_on_every_acquisition_attempt(self):
        path = self.write_capacity('{"sim": 1}')
        with (path.parent / 'sim.0.lock').open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            def update(seconds):
                self.assertEqual(seconds, 0.05)
                path.write_text('{"sim": 2}')
            with patch.dict(os.environ, self.env), ExitStack() as stack:
                with patch('desk.jobs.time.sleep', side_effect=update) as sleep:
                    acquire_lock('sim', None, ['true'], True, StringIO(), stack, 0.05)
                sleep.assert_called_once_with(0.05)
                self.assertEqual(self.holder('sim', 1)['pid'], os.getpid())
        self.assertIsNone(self.holder('sim', 1))

    def test_capacity_set_list_reset_and_validation(self):
        self.assertEqual(self.desk('capacity'), '')
        self.desk('capacity', 'sim', '4')
        self.desk('capacity', 'gpu', '2')
        path = self.root / 'state/locks/capacity.json'
        self.assertEqual(json.loads(path.read_text()), {'sim': 4, 'gpu': 2})
        self.assertEqual(self.desk('capacity').splitlines(),
                         ['gpu: 2 个位，已占 0 个', 'sim: 4 个位，已占 0 个'])
        started, release, process, _ = self.spawn_step('sim')
        self.wait_for(started.exists)
        self.assertIn('sim: 4 个位，已占 1 个', self.desk('capacity'))
        self.desk('capacity', 'sim', '--reset')
        self.assertEqual(json.loads(path.read_text()), {'gpu': 2})
        self.assertIn('sim: 1 个位，已占 1 个', self.desk('capacity'))
        self.desk('capacity', 'missing', '--reset')
        self.assertEqual(json.loads(path.read_text()), {'gpu': 2})
        for args in (('sim',), ('--reset',), ('sim', '0'), ('sim', '-1'),
                     ('sim', '1.5'), ('sim', 'true'), ('../bad', '2'),
                     ('sim:2', '2'), ('sim', '2', '--reset')):
            self.desk('capacity', *args, code=2)
        self.assertEqual(json.loads(path.read_text()), {'gpu': 2})
        release.touch()
        self.assertEqual(process.wait(timeout=3), 0)
        self.assertIn('sim: 1 个位，已占 0 个', self.desk('capacity'))
        self.assertEqual({p.name for p in path.parent.iterdir()},
                         {'capacity.json', 'capacity.lock', 'sim.0.lock'})

    def test_capacity_concurrent_updates_preserve_names(self):
        processes = [subprocess.Popen([sys.executable, BIN, 'capacity', name, '2'],
                                      env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True)
                     for name in ('sim', 'gpu', 'container', 'rosbag')]
        for process in processes:
            _, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 0, stderr)
        path = self.root / 'state/locks/capacity.json'
        self.assertEqual(json.loads(path.read_text()),
                         dict.fromkeys(('sim', 'gpu', 'container', 'rosbag'), 2))

    def test_status_full_capacity_all_holders_and_text_limit(self):
        self.desk('capacity', 'sim', '4')
        steps = [self.spawn_step('sim') for _ in range(4)]
        self.wait_for(lambda: all(step[0].exists() for step in steps))
        job, release, process = self.launch('sim')
        self.wait_for(lambda: self.waiting(job) == 'sim')
        state = json.loads(self.desk('status', '--json'))
        queued = state['queued'][0]
        self.assertEqual(queued['capacity'], 4)
        self.assertEqual({h['pid'] for h in queued['held_by']},
                         {step[2].pid for step in steps})
        text = self.desk('status')
        self.assertIn('（等 sim，4 个位都占着：', text)
        for step in steps:
            self.assertIn(f'被进程 {step[2].pid} 占着', text)
        # 保持排队，扩容后再占满六个位，验证文本截断而 JSON 完整。
        process.terminate()
        process.wait(timeout=3)
        self.desk('capacity', 'sim', '6')
        steps.extend(self.spawn_step('sim') for _ in range(2))
        self.wait_for(lambda: all(step[0].exists() for step in steps))
        job2, release2, process2 = self.launch('sim')
        self.wait_for(lambda: self.waiting(job2) == 'sim')
        state = json.loads(self.desk('status', '--json'))
        self.assertTrue(all(len(q['held_by']) == 6 for q in state['queued']))
        text = self.desk('status')
        for line in text.splitlines():
            if '（等 sim' in line:
                self.assertEqual(line.count('被进程'), 4)
                self.assertIn('等 6 个', line)
        for _, marker, _, _ in steps:
            marker.touch()
        release.touch()
        release2.touch()
        for _, _, step_process, _ in steps:
            self.assertEqual(step_process.wait(timeout=3), 0)
        self.assertEqual(process2.wait(timeout=3), 0)

    def test_status_partial_capacity_is_running(self):
        self.desk('capacity', 'sim', '4')
        started, release, process, _ = self.spawn_step('sim')
        self.wait_for(started.exists)
        self.desk('run', self.ident, '--lock', 'sim', '--no-wait', '--', 'true')
        job = self.query('select max(id) from jobs')[0][0]
        # 模拟刚写入 waiting_lock、尚未进行下一轮尝试的任务。
        with closing(sqlite3.connect(self.root / 'state/desk.db')) as db, db:
            db.execute("update jobs set waiting_lock='sim' where id=?", (job,))
        state = json.loads(self.desk('status', '--json'))
        self.assertEqual(state['queued'], [])
        self.assertEqual(len(state['running']), 1)
        self.assertIn('排队中 0 件', self.desk('status'))
        release.touch()
        self.assertEqual(process.wait(timeout=3), 0)

    def test_status_step_uses_explicit_capacity(self):
        self.desk('capacity', 'sim', '4')
        started1, release1, p1, _ = self.spawn_step('sim')
        self.wait_for(started1.exists)
        started2, release2, p2, _ = self.spawn_step('sim')
        self.wait_for(started2.exists)
        self.desk('run', self.ident, '--no-wait', '--', 'true')
        job = self.query('select max(id) from jobs')[0][0]
        started3, release3, p3, _ = self.spawn_step('sim:2', job)
        self.wait_for(lambda: self.waiting(job) == 'sim')
        queued = json.loads(self.desk('status', '--json'))['queued'][0]
        self.assertEqual(queued['capacity'], 2)
        self.assertEqual({h['pid'] for h in queued['held_by']}, {p1.pid, p2.pid})
        self.assertIn('2 个位都占着', self.desk('status'))
        self.assertFalse(started3.exists())
        release1.touch()
        self.assertEqual(p1.wait(timeout=3), 0)
        self.wait_for(started3.exists)
        release2.touch()
        release3.touch()
        self.assertEqual(p2.wait(timeout=3), 0)
        self.assertEqual(p3.wait(timeout=3), 0)
