import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1]/'bin/desk'


class Routing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, DESK_HOME=temp.name)
        self.repo = self.root/'one'
        self.child = self.repo/'two'
        self.child.mkdir(parents=True)
        self.file = self.root/'routing.json'
        self.data = dict(version=1, spaces={'one':[str(self.repo)],'two':[str(self.child)]},
                         skills=[], cases=[])
        for name,space in [('a','one'),('b','two'),('c','*')]:
            p = self.root/name
            p.write_text('PRIVATE BODY')
            self.data['skills'].append(dict(id=name,spaces=[space],terms=['task'],path=str(p)))
        self.save()

    def save(self):
        self.file.write_text(json.dumps(self.data))

    def cli(self,*args,code=0,raw=''):
        p = subprocess.run([BIN,*args],env=self.env,cwd=self.repo,input=raw,
                           capture_output=True,text=True,timeout=8)
        self.assertEqual(p.returncode,code,(p.stdout,p.stderr))
        self.assertNotIn('PRIVATE BODY',p.stdout)
        return p.stdout

    def ids(self, directory, query='task'):
        out = self.cli('route',query,'--cwd',directory,'--json')
        return [r['id'] for r in json.loads(out)['matches']]

    def test_spaces_and_abstention(self):
        link = self.root/'link'
        link.symlink_to(self.child)
        self.assertEqual(self.ids(link),['b','c'])
        self.assertEqual(self.ids(self.repo),['a','c'])
        self.assertEqual(self.ids(self.root/'one-other'),['c'])
        self.assertEqual(self.ids(self.repo,'multitasking'),[])

    def test_exclusion_and_reverse_conflict(self):
        self.data['skills'][2].update(conflicts=['a'],exclude=['omit'])
        self.save()
        self.assertEqual(self.ids(self.repo),['a'])
        self.assertEqual(self.ids(self.child,'task omit'),['b'])

    def test_cap_and_dedup(self):
        for key in ['d','e','f','g']:
            p=self.root/key
            p.touch()
            self.data['skills'].append(dict(id=key,path=str(p),spaces=['one'],terms=['task']))
        self.data['skills'][3]['path']=str(self.root/'a')
        self.save()
        self.assertEqual(self.ids(self.repo),['a','e','f'])

    def test_session(self):
        obj=json.loads(self.cli('hook','session-start',raw=json.dumps(dict(cwd=str(self.repo)))))
        self.assertIn('空间 one',obj['hookSpecificOutput']['additionalContext'])
        self.assertNotIn(str(self.child),str(obj))
        self.assertEqual(self.cli('hook','session-start',raw=json.dumps(dict(cwd=str(self.root)))),'')

    def test_watch_refresh_and_missing(self):
        audit=self.root/'routing-audit.json'
        self.cli('watch')
        self.assertTrue(json.loads(audit.read_text())['ok'])
        before=audit.stat().st_mtime_ns
        self.cli('watch')
        self.assertEqual(before,audit.stat().st_mtime_ns)
        (self.root/'a').unlink()
        self.cli('watch')
        self.assertEqual(json.loads(audit.read_text())['missing'],['a'])
        self.assertEqual(self.ids(self.repo),['c'])
        self.cli('govern',code=1)

    def test_bad_registry_does_not_break_session_or_watch(self):
        self.data['skills'][0]['spaces']=['unknown']
        self.save()
        self.cli('route','task',code=2)
        self.cli('watch')
        self.assertFalse(json.loads((self.root/'routing-audit.json').read_text())['ok'])
        self.assertIn('desk govern',self.cli('hook','session-start',raw='{}'))

    def test_show_uses_ticket_directory(self):
        ident = self.cli('add','task','--dir',self.child).strip()
        self.assertIn('建议入口：b、c', self.cli('show',ident))
        self.cli('done',ident)
        self.assertNotIn('建议入口：',self.cli('show',ident))

    def test_evaluation(self):
        self.data['cases']=[dict(cwd=str(self.repo),query='task',expected='b'),
                            dict(cwd=str(self.child),query='no match',expected=None)]
        self.save()
        result=json.loads(self.cli('govern','--json',code=1))
        self.assertEqual(result['top1'],.5)
        self.assertEqual(result['wrong'],[1])
        self.assertGreater(result['cross_entropy'],10)
