"""Disposable, synthetic sources: no installed Pi files, packages or external commands."""
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace

HELPER = Path(__file__).with_name('install_receipt.py')
SPEC = importlib.util.spec_from_file_location('install_receipt', HELPER)
core = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(core)


def put(path, data=b'first'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def tree(path):
    return {f.relative_to(path).as_posix(): f.read_bytes() if f.is_file() else None
            for f in path.rglob('*') if not f.relative_to(path).parts[0].startswith('backup-')}


class Receipt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.agent = self.base / 'my agent'
        self.source = self.base / 'fixture'
        self.file = put(self.source / 'skill/example/data.txt')
        self.dst = self.agent / 'skills/example/data.txt'
        self.receipt = self.agent / core.RECEIPT
        self.pi = ['pi', '--agent', self.agent, '--source', self.source]
        self.remove = ['remove', '--agent', self.agent]
        self.opts = SimpleNamespace(agent=self.agent, source=self.source, check=False,
                                    defaults=False, template_python=None)

    def cli(self, *args, fail=False, script=HELPER):
        p = subprocess.run([sys.executable, '-IB', script, *args], cwd=self.base, capture_output=True,
                           timeout=15, input=b'{"mcpServers":{}}')
        self.assertEqual(p.returncode != 0, fail, p.stderr.decode(errors='replace'))
        return p.stdout.decode().splitlines()

    def install_defaults(self, defaults, *, only_config=False, fail=False):
        args = ['config', '--agent', self.agent] if only_config else [*self.pi, '--defaults']
        result = subprocess.run([sys.executable, '-IB', HELPER, *args], cwd=self.base,
                                input=core.encode(defaults), capture_output=True, timeout=15)
        self.assertEqual(result.returncode != 0, fail, result.stderr)

    def test_config_uninstall_preview_keep_flags_restore_and_retry(self):
        mcp = put(self.agent / 'mcp.json', b'{"mcpServers":{"local":{"command":"mine"}},"mine":false}')
        settings = put(self.agent / 'settings.json', b'{"theme":"test","packages":["npm:mine"]}')
        defaults = {'mcpServers': {'local': {'command': 'mine'}, 'new': {'command': 'inert',
                    'env': {'CUSTOM': 'private-value'}}}, 'packages': ['npm:mine', 'npm:added']}
        self.install_defaults(defaults)
        before = tree(self.agent)
        self.assertNotIn(b'private-value', self.receipt.read_bytes())
        self.assertEqual(json.loads(self.receipt.read_bytes())['schema_version'], 2)
        self.install_defaults(defaults)
        self.assertEqual(len(list(self.agent.glob('backup-pi-*'))), 1)
        preview = self.cli(*self.remove, '--keep-skills', '--keep-mcp')
        self.assertEqual(preview, ['settings.json: packages[1]'])
        self.assertEqual(tree(self.agent), before)
        self.cli(*self.remove, '--keep-skills', '--keep-packages', '--apply')
        self.assertEqual(json.loads(mcp.read_bytes()), {'mcpServers': {'local': {'command': 'mine'}}, 'mine': False})
        self.assertEqual(before['settings.json'], settings.read_bytes())
        backup, = self.agent.glob('backup-uninstall-*')
        self.cli('recover', '--agent', self.agent, '--backup', backup, '--apply')
        self.assertEqual(tree(self.agent), before)
        self.cli(*self.remove, '--apply')
        self.assertEqual(json.loads(settings.read_bytes()), {'theme': 'test', 'packages': ['npm:mine']})
        self.assertEqual(self.cli(*self.remove), [])

    def test_config_only_keeps_legacy_files_and_manual_changes(self):
        self.cli(*self.pi)
        mcp = put(self.agent / 'mcp.json', b'{"mcpServers":{"old":{"command":"inert-old"}}}')
        defaults = {'mcpServers': {key: {'command': 'inert-' + key} for key in ('new', 'old', 'changed')},
                    'packages': ['npm:twice', 'npm:manual']}
        self.install_defaults(defaults, only_config=True)
        self.assertTrue(self.dst.exists())
        data = json.loads(mcp.read_bytes())
        data['mcpServers']['changed']['disabled'] = True
        mcp.write_bytes(core.encode(data))
        settings = put(self.agent / 'settings.json', b'{"packages":["npm:twice","npm:twice",{"source":"npm:manual"}]}')
        old = settings.read_bytes()
        self.cli(*self.remove, '--apply')
        self.assertEqual(settings.read_bytes(), old)
        del data['mcpServers']['new']
        self.assertEqual(json.loads(mcp.read_bytes()), data)
        self.assertFalse(self.dst.exists())

    def test_uninstall_releases_missing_and_changed_claims(self):
        self.install_defaults({'mcpServers': {'new': {'command': 'inert'}}, 'packages': ['npm:one']},
                              only_config=True)
        original = tree(self.agent)
        (self.agent / 'settings.json').unlink()
        put(self.agent / 'mcp.json', b'{"mcpServers":{"new":{"command":"mine"}}}')
        before = tree(self.agent)
        self.assertEqual(len(self.cli(*self.remove)), 2)
        self.assertEqual(before, tree(self.agent))
        self.cli(*self.remove, '--apply')
        self.assertNotIn('config', json.loads(self.receipt.read_bytes()))
        for name in ('mcp.json', 'settings.json'):
            put(self.agent / name, original[name])
        before = tree(self.agent)
        self.assertEqual(self.cli(*self.remove, '--apply'), [])
        self.assertEqual(before, tree(self.agent))

    def test_bad_config_receipt_cannot_remove_files(self):
        self.install_defaults({'mcpServers': {}, 'packages': ['npm:one']})
        doc = json.loads(self.receipt.read_bytes())
        valid = doc['config']['packages'][0]
        for invalid in ([], ['bad'], [valid, valid], [17]):
            doc['config']['packages'] = invalid
            self.receipt.write_bytes(core.encode(doc))
            before = tree(self.agent)
            self.cli(*self.remove, '--apply', fail=True)
            self.assertEqual(before, tree(self.agent))

    def test_invalid_owned_config_blocks_ordinary_file_deletion(self):
        self.install_defaults({'mcpServers': {'fixture': {'command': 'inert'}}, 'packages': ['npm:extra']})
        for invalid in (b'{', b'{"packages":true}', b'{"packages":[],"packages":[]}'):
            put(self.agent / 'settings.json', invalid)
            before = tree(self.agent)
            self.cli(*self.remove, '--apply', fail=True)
            self.assertEqual(before, tree(self.agent))

    def test_preview_rename_empty_directory_and_repeat(self):
        (self.file.parent / 'empty').mkdir()
        self.cli(*self.pi, '--check')
        self.assertFalse(self.agent.exists())
        self.cli(*self.pi)
        self.assertTrue((self.dst.parent / 'empty').is_dir())
        self.file.rename(self.file.with_name('new'))
        (self.file.parent / 'empty').rmdir()
        put(self.dst.parent / 'mine')
        self.cli(*self.pi)
        self.assertFalse(self.dst.exists())
        self.assertFalse((self.dst.parent / 'empty').exists())
        self.assertTrue((self.dst.parent / 'mine').exists())
        self.assertTrue((self.dst.parent / 'new').is_file())
        before = tree(self.agent), self.receipt.stat().st_mtime_ns, list(self.agent.glob('backup-*'))
        self.cli(*self.pi)
        self.assertEqual(before, (tree(self.agent), self.receipt.stat().st_mtime_ns, list(self.agent.glob('backup-*'))))

    def test_legacy_matching_file_never_owned(self):
        put(self.dst)
        self.cli(*self.pi)
        self.assertEqual(json.loads(self.receipt.read_bytes())['entries'], {})
        self.cli(*self.remove, '--apply')
        self.file.write_bytes(b'new')
        self.cli(*self.pi, fail=True)
        self.assertEqual(self.dst.read_bytes(), b'first')

    def test_unmanaged_conflict_preserves_user_data(self):
        put(self.dst, b'personal')
        put(self.agent / 'SYSTEM.md')
        put(self.agent / 'tools.json')
        before = tree(self.agent)
        self.cli(*self.pi, fail=True)
        self.assertEqual(tree(self.agent), before)

    def test_edited_or_missing_not_overwritten(self):
        self.cli(*self.pi)
        self.dst.write_bytes(b'edit')
        self.cli(*self.pi, fail=True)
        self.file.rename(self.file.with_name('new'))
        self.cli(*self.pi)
        self.cli(*self.remove, '--apply')
        self.assertEqual(self.dst.read_bytes(), b'edit')
        self.file.with_name('new').rename(self.file)
        self.dst.unlink()
        self.cli(*self.pi, fail=True)
        self.assertFalse(self.dst.exists())

    def test_keep_flags_preview_remove_and_recover(self):
        put(self.source / 'prompts/AGENTS.md')
        self.cli(*self.pi)
        put(self.dst.parent / 'other')
        before = tree(self.agent)
        self.assertEqual(self.cli(*self.remove, '--keep-skills'), ['AGENTS.md'])
        self.assertEqual(before, tree(self.agent))
        self.cli(*self.remove, '--keep-prompts', '--apply')
        self.assertTrue((self.agent / 'AGENTS.md').exists())
        self.assertFalse(self.dst.exists())
        self.assertTrue((self.dst.parent / 'other').is_file())
        backup, = self.agent.glob('backup-uninstall-*')
        recover = ['recover', '--agent', self.agent, '--backup', backup]
        self.assertIn('skills/example/data.txt', self.cli(*recover))
        self.assertFalse(self.dst.exists())
        self.cli(*recover, '--apply')
        self.assertEqual(tree(self.agent), before)
        self.assertEqual(self.cli(*recover), [])

    def test_rejects_unsafe_receipt_entries(self):
        self.cli(*self.pi)
        doc = json.loads(self.receipt.read_bytes())
        for name in ('../x', '/x', 'a:b', 'skills/../../x', 'extensions/bad.',
                     'skills/back\\slash', 'auth.json', 'models.json', 'tools.json', 'SYSTEM.md', 'settings.json'):
            with self.subTest(name=name):
                self.receipt.write_bytes(core.encode({**doc, 'entries': {name: core.fingerprint(b'x')}}))
                with self.assertRaises(ValueError):
                    core.install_pi(self.opts)
        for raw in (b'{}', b'{"x":1,"x":2}', core.encode({**doc, 'root': str(self.base)}),
                    core.encode({**doc, 'scope': 'shared'}), core.encode({**doc, 'schema_version': True})):
            self.receipt.write_bytes(raw)
            self.cli(*self.remove, '--apply', fail=True)
            self.assertTrue(self.dst.exists())

    def test_file_links_and_overlap_rejected(self):
        self.dst.parent.mkdir(parents=True)
        os.link(self.file, self.dst)
        self.cli(*self.pi, fail=True)
        self.assertFalse(self.receipt.exists())
        self.cli('pi', '--agent', self.source / 'nested', '--source', self.source, fail=True)
        self.assertFalse((self.source / 'nested').exists())

    def test_backup_failure_blocks_all_writes(self):
        core.install_pi(self.opts)
        self.file.write_bytes(b'changed')
        before = tree(self.agent)
        with mock.patch.object(shutil, 'copy2', side_effect=OSError('backup full')):
            with self.assertRaisesRegex(OSError, 'backup full'):
                core.install_pi(self.opts)
        self.assertEqual(before, tree(self.agent))
        core.install_pi(self.opts)
        self.assertEqual(self.dst.read_bytes(), b'changed')

    def test_update_failure_after_retirement_rolls_back_and_retries(self):
        core.install_pi(self.opts)
        before = tree(self.agent)
        self.file.rename(self.file.with_name('different'))
        real = os.replace
        def blocked(src, dst):
            if dst == self.receipt:
                self.assertFalse(self.dst.exists())
                self.assertTrue(self.dst.with_name('different').exists())
                raise OSError('receipt blocked')
            real(src, dst)
        with mock.patch.object(os, 'replace', blocked), self.assertRaisesRegex(OSError, 'receipt blocked'):
            core.install_pi(self.opts)
        self.assertEqual(before, tree(self.agent))
        core.install_pi(self.opts)
        self.assertTrue(self.dst.with_name('different').exists())

    def test_other_installer_and_late_user_change(self):
        self.agent.mkdir()
        with core.locked(self.agent), self.assertRaises(OSError):
            core.install_pi(self.opts)
        self.assertEqual(tree(self.agent), {})
        core.install_pi(self.opts)
        self.file.write_bytes(b'changed')
        real = shutil.copy2
        def concurrent(src, dst):
            real(src, dst)
            if src == self.file:
                self.dst.write_bytes(b'user edit')
        with mock.patch.object(shutil, 'copy2', concurrent), self.assertRaises(ValueError):
            core.install_pi(self.opts)
        self.assertEqual(self.dst.read_bytes(), b'user edit')

    def test_recovery_rejects_tampering_later_edits_and_missing_backup(self):
        self.cli(*self.pi)
        self.file.write_bytes(b'v2')
        self.cli(*self.pi)
        backup, = self.agent.glob('backup-pi-*/skills/example/data.txt')
        folder = backup.parents[2]
        args = ['recover', '--agent', self.agent, '--backup', folder, '--apply']
        journal = folder / core.JOURNAL
        original = journal.read_bytes()
        data = json.loads(original)
        data['changes']['auth.json'] = data['changes'].pop('skills/example/data.txt')
        journal.write_bytes(core.encode(data))
        put(self.agent / 'auth.json', b'v2')
        self.cli(*args, fail=True)
        journal.write_bytes(original)
        self.dst.write_bytes(b'user edit')
        self.cli(*args, fail=True)
        self.assertEqual(self.dst.read_bytes(), b'user edit')
        self.dst.write_bytes(b'v2')
        backup.unlink()
        self.cli(*args, fail=True)
        self.assertEqual(self.dst.read_bytes(), b'v2')

    def test_failed_second_config_restores_ordinary_files_and_first_config(self):
        put(self.agent / 'mcp.json', b'{"mcpServers":{},"mine":true}\r\n')
        settings = put(self.agent / 'settings.json', b'{"packages":[]}')
        before = tree(self.agent)
        self.opts.defaults = True
        defaults = b'{"mcpServers":{"fixture":{"command":"demo"}},"packages":["npm:fixture"]}'
        real = os.replace

        def fail(src, dst):
            if dst == settings:
                self.assertTrue(self.dst.exists())
                self.assertIn(b'fixture', (self.agent / 'mcp.json').read_bytes())
                raise OSError('settings busy')
            real(src, dst)

        with mock.patch.object(os, 'replace', fail), mock.patch.object(sys, 'stdin', io.TextIOWrapper(
                io.BytesIO(defaults))), self.assertRaisesRegex(OSError, 'settings busy'):
            core.install_pi(self.opts)
        self.assertEqual(tree(self.agent), before)

    def test_bash_template_joined_to_recoverable_batch(self):
        put(self.source / 'mcp/mcp.json.template', b'{"mcpServers":{"seep":{"command":"<SEEP_PYTHON>"}}}')
        put(self.agent / 'mcp.json', b'{"title":"local"}')
        before = tree(self.agent)
        self.cli(*self.pi, '--template-python', 'demo')
        self.assertIn(b'demo', (self.agent / 'mcp.json').read_bytes())
        backup, = self.agent.glob('backup-pi-*')
        self.cli('recover', '--agent', self.agent, '--backup', backup, '--apply')
        self.assertEqual(tree(self.agent), before)

    def test_interrupted_rollback_recover_and_retry(self):
        self.cli(*self.pi)
        before = tree(self.agent)
        self.file.write_bytes(b'updated')
        real = os.replace

        def fail(src, dst):
            if dst == self.receipt or (dst == self.dst and self.dst.read_bytes() == b'updated'):
                raise OSError('busy')
            real(src, dst)

        with mock.patch.object(os, 'replace', fail), self.assertRaisesRegex(RuntimeError, 'manual recovery'):
            core.install_pi(self.opts)
        backup, = self.agent.glob('backup-pi-*/skills/example/data.txt')
        self.assertEqual(self.dst.read_bytes(), b'updated')
        self.cli('recover', '--agent', self.agent, '--backup', backup.parents[2], '--apply')
        self.assertEqual(tree(self.agent), before)
        self.cli(*self.pi)
        self.assertEqual(self.dst.read_bytes(), b'updated')

    def test_shared_cli_update_remove_and_recover(self):
        target = self.base / 'shared'
        manifest = self.base / 'state/shared-skills-manifest.json'
        script = HELPER.parent / 'kettu-bot/install_shared_skills.py'
        args = ['--source', self.source / 'skill', '--target', target, '--manifest', manifest,
                '--backup-root', self.base / 'backups']
        put(target / 'other/file')
        self.cli(*args, script=script)
        put(target / 'example/private')
        self.file.write_bytes(b'v2')
        self.cli(*args, script=script)
        backup = json.loads(manifest.read_bytes())['backup_directory']
        opts = ['--scope', 'shared', '--agent', target, '--apply']
        self.cli('recover', *opts, '--backup', backup)
        self.assertEqual((target / 'example/data.txt').read_bytes(), b'first')
        self.cli('remove', *opts)
        self.assertEqual(tree(target).keys(), {'example', 'example/private', 'other', 'other/file', core.RECEIPT})

    def test_staged_failure_reverts_all_roots_and_removes_new_directories(self):
        stage = self.base / 'stage'
        put(stage / 'pi/AGENTS.md')
        put(stage / 'state/install-summary.json', b'{}')
        shared = self.base / 'shared'
        state = self.base / 'state'
        opts = SimpleNamespace(agent=self.agent, stage=stage, state=state,
                               shared=shared, source=self.source / 'skill')
        real = core.replace
        def fail(path, old, value, expected=None):
            if path.name == 'install-summary.json':
                self.assertTrue(self.receipt.is_file())
                self.assertTrue((shared / 'example/data.txt').is_file())
                raise OSError('state write failed')
            real(path, old, value, expected)
        with mock.patch.object(core, 'replace', fail), mock.patch.object(sys, 'stdin', io.TextIOWrapper(
                io.BytesIO(b'{"mcpServers":{"fixture":{"command":"test"}}}'))):
            with self.assertRaisesRegex(OSError, 'state write failed'):
                core.install_staged(opts)
        for root in (self.agent, shared, state):
            self.assertFalse(root.exists(), root)


if __name__ == '__main__':
    unittest.main()
