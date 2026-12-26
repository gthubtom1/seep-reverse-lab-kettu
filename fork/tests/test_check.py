"""Exercise the public CLI against disposable local Git histories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CHECK = Path(__file__).resolve().parents[1] / 'check.py'
LOCAL = '本地 文件.txt'
DEP = 'api/旧 接口.txt'
LEDGER = 'fork/changes.json'


class CheckTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root,
                                       env=self.env).decode().strip()

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding='utf8')

    def commit(self, *parents):
        self.git('add', '-A')
        args = ['commit-tree', self.git('write-tree'), '-m', 'fixture']
        for parent in parents:
            args.extend(['-p', parent])
        oid = self.git(*args)
        self.git('update-ref', 'HEAD', oid)
        return oid

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='fork test ')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
                        GIT_AUTHOR_EMAIL='test@example.invalid',
                        GIT_COMMITTER_EMAIL='test@example.invalid')
        self.git('init', '-q')
        self.write(DEP, 'original')
        self.base = self.commit()
        entry = dict(id='TEST', owner='test', purpose='example', remove_when='done',
                     paths=[LOCAL, LEDGER], introduction={'method': 'first-add'},
                     acceptance=['check'], upstream_dependencies=[
                         dict(path='api', kind='tree', trigger='review API')])
        self.ledger = dict(schema_version=1, base=self.base, entries=[entry])
        self.write(LEDGER, json.dumps(self.ledger))
        self.write(LOCAL, 'local')
        self.local = self.commit(self.base)

    def check(self, code, *args):
        proc = subprocess.run([sys.executable, '-B', str(CHECK), '--json',
                               '--local', self.local, *args], cwd=self.root,
                              env=self.env, capture_output=True)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def upstream(self, path, content):
        self.git('read-tree', '--reset', '-u', self.base)
        self.write(path, content)
        return self.commit(self.base)

    def test_inventory_and_clean_comparison(self):
        self.git('update-ref', 'refs/remotes/origin/main', self.base)
        report = self.check(10)
        self.assertIsNone(report['U'])
        self.assertEqual(report['introductions']['TEST'][LOCAL], self.local)
        self.check(0, '--upstream', self.base)
        post = self.check(0, '--upstream', self.base, '--result', self.local)
        self.assertEqual(len(post['remaining']), 2)

    def test_unregistered(self):
        self.write('漏 登', 'new')
        self.local = self.commit(self.local)
        self.assertEqual(self.check(20)['unregistered'], ['漏 登'])

    def test_dependency_only(self):
        upstream = self.upstream(DEP, 'changed')
        report = self.check(20, '--upstream', upstream)
        self.assertEqual(report['dependency_impacts'][0]['affected'], [DEP])
        self.assertFalse(report['same_name'])

    def test_deletion_and_rename(self):
        self.git('read-tree', '--reset', '-u', self.base)
        target = 'api2/新 名'
        self.write(target, 'original')
        (self.root / DEP).unlink()
        renamed = self.commit(self.base)
        report = self.check(20, '--upstream', renamed)
        self.assertEqual(report['upstream_changes'][0]['paths'], [DEP, target])
        self.assertEqual(report['unknown'], [target])
        self.assertEqual(report['dependency_impacts'][0]['affected'], [DEP])
        (self.root / target).unlink()
        deleted = self.commit(renamed)
        report = self.check(20, '--upstream', deleted)
        self.assertEqual(report['upstream_changes'][0]['status'], 'D')

    def test_same_name_and_loss(self):
        upstream = self.upstream(LOCAL, 'other')
        report = self.check(20, '--upstream', upstream)
        self.assertEqual(report['same_name'], [LOCAL])
        result = self.commit(self.local, upstream)
        post = self.check(20, '--upstream', upstream, '--result', result)
        self.assertEqual(set(post['unexpected_loss']), {LOCAL, LEDGER})
        self.assertFalse(post['retirement_candidates'])

    def test_retirement_and_extra_result(self):
        upstream = self.upstream(LOCAL, 'local')
        self.git('read-tree', '--reset', '-u', self.local)
        self.write('extra', 'unplanned')
        result = self.commit(self.local, upstream)
        post = self.check(20, '--upstream', upstream, '--result', result)
        self.assertEqual(post['retirement_candidates'], [LOCAL])
        self.assertEqual(post['unregistered'], ['extra'])
        self.assertFalse(post['unexpected_loss'])

    def test_invalid_history(self):
        unrelated = self.commit()
        self.check(2, '--upstream', unrelated)
        self.check(2, '--upstream', 'missing-ref')
        self.check(2, '--result', self.local)
        upstream = self.upstream(DEP, 'changed')
        for result in (upstream, self.local):
            self.check(2, '--upstream', upstream, '--result', result)
        self.local = unrelated
        self.check(2)

    def test_dirty_read_only(self):
        self.write(LEDGER, 'broken staged ledger')
        self.git('add', LEDGER)
        self.write(LOCAL, 'edited')
        self.write('new', 'untracked')

        def snapshot():
            return (self.git('rev-parse', 'HEAD'), self.git('--no-optional-locks',
                    'status', '--porcelain', '-z'),
                    [(self.root / p).read_bytes() for p in
                     ('.git/index', LOCAL, LEDGER, 'new')])

        before = snapshot()
        report = self.check(20)
        self.assertTrue(report['dirty'])
        self.assertFalse(report['state_changed'])
        self.assertEqual(snapshot(), before)

    def test_invalid_registration(self):
        self.ledger['entries'][0]['paths'].append('fork/**')
        self.write(LEDGER, json.dumps(self.ledger))
        self.local = self.commit(self.local)
        self.check(2)
