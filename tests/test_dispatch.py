import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'desk'
FAKE = """
import os,sys,json,pathlib
args=sys.argv
assert '--no-subagents' in args and os.environ['DESK_WORKER']=='1'
assert 'DESK_SESSION_ID' not in os.environ
model=args[args.index('--model')+1]
mode=args[args.index('--sandbox')+1]
with open('calls','a') as f:
    print(model,mode,file=f)
if os.getenv('FAIL_WORKER') and mode=='workspace-write':
    sys.exit(1)
pathlib.Path(args[args.index('-o')+1]).write_text(
    os.environ.get('GRADE','{"level":"D2","risk":[]}') if mode=='read-only' else 'ok')
"""


# This branch uses an external codex-accept. Keep tests independent of its installation.
RUNNER = """
import json, pathlib, shlex, subprocess, sys
args=sys.argv
def opt(k): return args[args.index(k)+1]
folder=pathlib.Path(opt('--report-dir'))
folder.mkdir()
argv=shlex.split(next(v for v in args if v.startswith('--test=')).split('=',1)[1])
try:
    p=subprocess.run(argv, capture_output=True, text=True)
    code=p.returncode
    status='partial' if 'Ran 0 tests' in p.stderr else 'fail' if code else 'pass'
except OSError:
    status,code='error',None
check=dict(stage='test', argv=argv, status=status, exit_code=code)
report=dict(schema_version=1, ticket=opt('--ticket'), cwd=str(pathlib.Path.cwd()),
            ended_at='2026-12-30T00:00:00Z', status='fail' if status=='error' else status,
            checks=[check], pending=[])
(folder/'report.json').write_text(json.dumps(report))
sys.exit({'pass':0, 'fail':1, 'partial':3, 'error':1}[status])
"""


class DispatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        exe = self.root / 'codex'
        exe.write_text('#!' + sys.executable + '\n' + FAKE)
        exe.chmod(0o700)
        runner = self.root / 'runner'
        runner.write_text('#!' + sys.executable + '\n' + RUNNER)
        runner.chmod(0o700)
        self.env = dict(os.environ, DESK_HOME=str(self.root/'state'), DESK_SESSION_ID='parent',
                        PATH=str(self.root)+os.pathsep+os.environ['PATH'],
                        DESK_ACCEPT_BIN=str(runner))
        for key in ('DESK_JOB_ID','DESK_WORKER'):
            self.env.pop(key, None)
        self.ident = self.desk('add', 'demo')

    def desk(self, *args, code=0):
        p = subprocess.run([BIN, *args], env=self.env, cwd=self.root, text=True,
                           capture_output=True, timeout=20)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        return p.stdout.strip()

    def dispatch(self, cmd, code=0):
        return self.desk('dispatch', self.ident, '--task', 'demo', '--test', cmd, code=code)

    def calls(self):
        return (self.root/'calls').read_text().splitlines()

    def test_classify_then_upgrade_and_pass(self):
        self.desk('claim', self.ident)
        self.dispatch("""python3 -c "import pathlib;assert 'sol' in pathlib.Path('calls').read_text()" """)
        self.assertEqual(self.calls(), ['gpt-6.3-astra read-only', 'gpt-6-luna workspace-write',
                                       'gpt-6.2-sol workspace-write'])
        checks = json.loads(self.desk('checks', self.ident, '--json'))
        self.assertEqual([x['status'] for x in checks['runs']], ['fail','pass'])
        self.assertIn('luna', self.desk('model', self.ident))

    def test_ceiling_and_no_more_calls(self):
        self.desk('claim', self.ident)
        self.desk('model', self.ident, '--level', 'D1', '--risk', 'core')
        self.dispatch('python3 -c "exit(1)"', code=1)
        self.dispatch('python3 -c "exit(1)"', code=3)
        self.assertEqual(self.calls(), ['gpt-6.3-astra workspace-write']*2)

    def test_partial_does_not_escalate(self):
        self.desk('claim', self.ident)
        self.desk('model', self.ident, '--level', 'D2')
        self.dispatch("python3 -m unittest discover", code=3)
        self.assertEqual(len(self.calls()), 1)

    def test_bad_classification(self):
        self.desk('claim', self.ident)
        self.env['GRADE'] = '{"level":"D2","risk":["invalid"]}'
        self.dispatch('true', code=2)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.desk('model', self.ident, '--json'), 'null')

    def test_guards(self):
        self.dispatch('true', code=3)
        self.desk('claim', self.ident)
        self.env['DESK_WORKER'] = '1'
        self.dispatch('true', code=2)
        self.env.pop('DESK_WORKER')
        self.env['DESK_SESSION_ID'] = 'other'
        self.dispatch('true', code=3)
        self.env['DESK_SESSION_ID'] = 'parent'
        self.desk('ask', self.ident, 'question', '--rec', 'rec')
        self.dispatch('true', code=3)
        self.assertFalse((self.root/'calls').exists())

    def test_worker_or_runner_error_does_not_escalate(self):
        self.desk('claim', self.ident)
        self.desk('model', self.ident, '--level', 'D2')
        self.env['FAIL_WORKER'] = '1'
        self.dispatch('true', code=2)
        self.env.pop('FAIL_WORKER')
        self.dispatch('missing-test-program-000', code=2)
        self.assertEqual(self.calls(), ['gpt-6-luna workspace-write']*2)
        self.assertEqual(json.loads(self.desk('model', self.ident, '--json'))['failures'], 0)
