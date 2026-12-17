"""Exercise CLI behavior without a GPU, systemd, or a real ticket database."""
from io import StringIO
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from desk import gpu
from test_workflow import BIN, RUNNER


class Operations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, DESK_HOME=str(self.root / 'store'),
                        DESK_ACCEPT_BIN=str(self.root / 'runner'),
                        PATH=f"{self.root}:{os.environ['PATH']}",
                        DESK_SYSTEMD_RUN=str(self.root / 'systemd-run'),
                        DESK_LOG_ROOT=str(self.root / 'logs'), DESK_NOTIFY_SEND=shutil.which('true'))
        self.env.pop('DESK_JOB_ID', None)
        self.script('runner', RUNNER)
        self.script('nvidia-smi', "print('0, 1024, 4096')")
        self.script('systemd-run', """import subprocess,sys
sys.exit(subprocess.call(sys.argv[sys.argv.index('--')+1:]))""")
        self.t = self.call('add','样本','--project','lab')

    def script(self, name, source):
        p = self.root/name
        p.write_text('#!'+sys.executable+'\n'+source)
        p.chmod(0o700)

    def call(self, *args, code=0):
        p = subprocess.run([BIN,*args],cwd=self.root,env=self.env,text=True,
                           capture_output=True,timeout=8)
        self.assertEqual(p.returncode,code,(p.stdout,p.stderr))
        return (p.stdout if not code else p.stderr).strip()

    def test_gpu_query_and_retry(self):
        self.assertEqual(json.loads(self.call('gpu','--json'))[0]['free_mib'],1024)
        opts = ['accept',self.t,'--gpu-free-mib','2048','--test','ok']
        self.assertIn('显存不足',self.call(*opts,code=2))
        run = json.loads(self.call('checks',self.t,'--json'))['runs'][0]
        self.assertEqual(run['locks'],['gpu'])
        self.assertFalse(Path(run['report']).exists())
        self.assertIn('已占 0 个',self.call('capacity'))
        self.call('done',self.t,code=3)
        self.script('nvidia-smi',"print('0, 2048, 4096')")
        self.call(*opts)
        self.call('done',self.t)
        stats = json.loads(self.call('checks',self.t,'--json'))['summary']
        self.assertEqual(stats['by_name'][0]['recovered'],1)
        self.assertEqual(stats['spans']['ignored'],1)

    def test_background_gpu(self):
        opts=['run',self.t,'--gpu-free-mib','2048','--','touch','started']
        self.call(*opts,code=2)
        self.assertFalse((self.root/'started').exists())
        self.assertIn('失败',self.call('jobs',self.t))
        self.script('nvidia-smi',"print('0, 3072, 4096')")
        self.call(*opts)
        self.assertTrue((self.root/'started').exists())

    def test_bad_telemetry(self):
        for body in ["print('0, N/A, 4096')", "print('0, 1024, 4096\\n1, 3000, 4096')",
                     'exit(1)', "print('0, 9000, 4096')"]:
            self.script('nvidia-smi',body)
            self.call('accept',self.t,'--gpu-free-mib','1','--test','ok',code=2)
        self.assertEqual(json.loads(self.call('checks','--json'))['summary']['statuses'],{'error':4})

    def test_wait_recovers(self):
        with patch.object(gpu,'snapshot',side_effect=[
            [dict(free_mib=n,total_mib=4096,index=0)] for n in [500,2048]
        ]), patch('desk.gpu.time.sleep') as sleep:
            gpu.wait_for_memory(2048,20,StringIO())
            sleep.assert_called_once()

    def test_invalid_flags(self):
        for spec in [['--gpu-free-mib','0'],['--gpu-wait','1'],
                     ['--gpu-free-mib','1','--lock','gpu:2']]:
            self.call('accept',self.t,'--test','ok',*spec,code=2)
        self.assertEqual(json.loads(self.call('checks','--json'))['runs'],[])

    def test_lesson_requires_valid_evidence(self):
        note=['learn',self.t,'--when','离线对比','--action','检查总体结果']
        self.call(*note,code=3)
        self.call('accept',self.t,'--test','ok')
        self.call(*note)
        self.call(*note[:-1],'同时检查门限')
        result=json.loads(self.call('lessons','--project','lab','--query','门限','--json'))
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['action'],'同时检查门限')
        self.assertEqual(self.call('lessons','--project','other','--json'),'[]')
        Path(result[0]['report']).write_text('{}')
        self.assertEqual(self.call('lessons','--json'),'[]')
        self.assertIn('证据失效',self.call('lessons','--all'))

    def test_failed_recheck_and_withdrawal(self):
        note=['learn',self.t,'--when','A','--action','B']
        self.call('accept',self.t,'--test','ok')
        self.call(*note)
        self.call('accept',self.t,'--test','fail',code=1)
        self.assertEqual(self.call('lessons','--json'),'[]')
        self.call('accept',self.t,'--test','ok')
        self.assertEqual(self.call('lessons','--json'),'[]')
        self.call(*note)
        self.call('drop',self.t,'--reason','取消')
        self.assertEqual(self.call('lessons','--json'),'[]')
        self.call(*note,code=3)
