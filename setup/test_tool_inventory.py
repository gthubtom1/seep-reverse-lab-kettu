"""Exercise the inventory through its public CLI in disposable data and scan roots."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch


CLI = Path(__file__).resolve().parents[1] / 'Tool' / 'scripts' / 'tool_inventory.py'


def load_core():
    spec = importlib.util.spec_from_file_location('tool_inventory', CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def link_directory(link, destination):
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(destination), str(link))
    else:
        link.symlink_to(destination, target_is_directory=True)


class ToolInventoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.data = self.work / 'agent A'
        self.scan_root = self.work / '工具 A'
        self.scan_root.mkdir()
        self.env = os.environ.copy()
        # A copied Windows python.exe needs its matching runtime DLL.
        self.env['PATH'] = os.pathsep.join((str(Path(sys.executable).parent), os.defpath))

    def cli(self, *args, data=None, success=True):
        result = subprocess.run(
            [sys.executable, '-B', str(CLI), '--data-root', str(data or self.data), *map(str, args)],
            cwd=self.work, env=self.env, capture_output=True, encoding='utf-8', timeout=45,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return result

    def rows(self, *filter_args, data=None):
        result = self.cli('list', *filter_args, data=data)
        return {Path(row['path']): row for row in json.loads(result.stdout)['tools']}

    def candidate(self, folder, name, content=b'inventory fixture\n'):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + ('.exe' if os.name == 'nt' else ''))
        path.write_bytes(content)
        path.chmod(0o755)
        return path

    def test_exact_instance_and_verification_lifecycle(self):
        good = self.candidate(self.scan_root, 'python')
        shutil.copy2(sys.executable, good)
        bad = self.candidate(self.work / '工具 B', 'python')
        unknown = self.candidate(self.scan_root, 'unknown-viewer')
        (self.scan_root / 'notes.txt').write_text('ordinary document', encoding='utf-8')

        self.cli('scan', self.scan_root)
        initial = self.rows()
        self.assertEqual(set(initial), {good, unknown})
        self.assertEqual(initial[good]['verification']['status'], 'unverified')
        self.cli('verify', good)
        verified = self.rows('python')[good]
        self.assertEqual(verified['verification']['status'], 'verified')
        self.assertEqual(Path(verified['invocation']['program']), good)
        self.cli('scan', bad.parent, '--verify', success=False)
        pair = self.rows('python')
        self.assertEqual(set(pair), {good, bad})
        self.assertEqual(pair[good]['verification']['status'], 'verified')
        self.assertEqual(pair[bad]['verification']['status'], 'failed')
        self.assertEqual(self.rows()[unknown]['verification']['status'], 'unverified')

        self.cli('scan', self.scan_root)
        self.assertEqual(self.rows()[good]['verification']['status'], 'verified')
        good.write_bytes(b'replacement binary\n')
        self.cli('scan', self.scan_root)
        self.assertEqual(self.rows()[good]['verification']['status'], 'unverified')
        good.unlink()
        self.cli('scan', self.scan_root)
        rows = self.rows()
        self.assertEqual(rows[good]['presence'], 'missing')
        self.assertEqual(rows[bad]['presence'], 'present')
        self.assertEqual(rows[bad]['verification']['status'], 'failed')

    def test_directory_replacing_a_verified_program_is_reported_missing(self):
        for action in ('scan', 'verify'):
            with self.subTest(action=action):
                folder = self.scan_root / action
                tool = self.candidate(folder, 'python')
                shutil.copy2(sys.executable, tool)
                self.cli('scan', folder, '--verify')
                self.assertEqual(self.rows()[tool]['verification']['status'], 'verified')
                tool.unlink()
                tool.mkdir()
                if action == 'scan':
                    result = self.cli('scan', folder)
                else:
                    result = self.cli('verify', tool, success=False)
                    self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)['counts']['verified'], 0)
                record = self.rows()[tool]
                self.assertEqual((record['presence'], record['verification']['status']), ('missing', 'unverified'))
                self.assertEqual(record['previous_verification']['status'], 'verified')

    def test_same_size_and_timestamp_replacement_loses_verified_state(self):
        tool = self.candidate(self.scan_root, 'python')
        shutil.copy2(sys.executable, tool)
        self.cli('scan', self.scan_root, '--verify')
        self.assertEqual(self.rows()[tool]['verification']['status'], 'verified')
        original = tool.stat()
        with tool.open('r+b') as stream:
            first = stream.read(1)
            stream.seek(0)
            stream.write(bytes([first[0] ^ 1]))
        os.utime(tool, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.cli('scan', self.scan_root)
        self.assertEqual(self.rows()[tool]['verification']['status'], 'unverified')

    def test_queries_are_read_only_and_data_roots_are_independent(self):
        self.assertEqual(self.rows(), {})
        self.assertFalse((self.data / 'tools.json').exists())
        tool = self.candidate(self.scan_root, 'viewer')
        self.cli('scan', self.scan_root)
        store = self.data / 'tools.json'
        before = store.read_bytes()
        self.assertEqual(json.loads(before)['schema_version'], 1)
        self.assertEqual(set(self.rows()), {tool})
        self.assertEqual(self.rows(data=self.work / 'agent B'), {})
        self.assertEqual(store.read_bytes(), before)

    def test_home_relative_roots_work_outside_a_shell(self):
        home = self.work / 'user home'
        candidate = self.candidate(home / 'my tools', 'viewer')
        self.env.update(HOME=str(home), USERPROFILE=str(home))
        self.cli('scan', '~/my tools', data='~/.pi/agent')
        store = home / '.pi' / 'agent' / 'tools.json'
        self.assertTrue(store.is_file())
        self.assertEqual(set(self.rows(data=store.parent)), {candidate})
        self.assertFalse((self.work / '~').exists())

    def test_concurrent_directory_additions_merge(self):
        files = [self.candidate(self.work / f'source {n}', 'viewer') for n in range(4)]
        with ThreadPoolExecutor(max_workers=len(files)) as pool:
            list(pool.map(lambda path: self.cli('scan', path.parent), files))
        self.assertEqual(set(self.rows()), set(files))
        self.assertEqual(len(json.loads((self.data / 'tools.json').read_bytes())['tools']), len(files))

    def test_large_scan_reports_counts_and_persists_every_instance(self):
        for n in range(35):
            self.candidate(self.scan_root, f'viewer-{n}')
        receipt = json.loads(self.cli('scan', self.scan_root).stdout)
        self.assertEqual(receipt['counts']['added'], 35)
        self.assertEqual(receipt['counts']['total'], 35)
        self.assertLess(len(receipt['tools']), 35)
        self.assertEqual(len(self.rows('viewer')), 35)

    def test_invalid_or_newer_inventory_survives_write_attempt(self):
        self.data.mkdir()
        store = self.data / 'tools.json'
        self.candidate(self.scan_root, 'viewer')
        for content in (b'{broken', b'{"schema_version": 999, "tools": []}'):
            with self.subTest(content=content):
                store.write_bytes(content)
                result = self.cli('scan', self.scan_root, success=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(store.read_bytes(), content)

    def test_incomplete_verified_row_stays_queryable_without_claiming_success(self):
        tool = self.candidate(self.scan_root, 'viewer')
        self.cli('scan', self.scan_root)
        store = self.data / 'tools.json'
        saved = json.loads(store.read_bytes())
        saved['tools'][0]['verification'] = {'status': 'verified'}
        original = json.dumps(saved).encode('utf-8')
        store.write_bytes(original)
        self.assertEqual(self.rows()[tool]['verification']['status'], 'unverified')
        self.assertEqual(store.read_bytes(), original)

    def test_verified_summary_requires_nonblank_string_without_rewriting_inventory(self):
        tool = self.candidate(self.scan_root, 'python')
        shutil.copy2(sys.executable, tool)
        failed = self.candidate(self.scan_root, 'failed-viewer')
        unverified = self.candidate(self.scan_root, 'unverified-viewer')
        self.cli('scan', self.scan_root, '--verify')
        store = self.data / 'tools.json'
        saved = json.loads(store.read_bytes())
        by_path = {Path(row['path']): row for row in saved['tools']}
        evidence = by_path[tool]['verification'].copy()
        self.assertEqual(evidence['status'], 'verified')
        by_path[tool]['custom_row'] = {'keep': True}
        by_path[failed]['verification'] = {'status': 'failed', 'reason': 'launch_error', 'custom': 1}
        by_path[unverified]['verification'] = {'status': 'unverified', 'summary': '  ', 'custom': 2}
        missing = object()
        for summary in (missing, '', ' \t\r\n', '\u2003', None, 0, True, [], {},
                        evidence['summary'], '  Python 3.12.0 \n'):
            with self.subTest(summary=summary):
                verification = dict(evidence, custom_evidence={'keep': True})
                if summary is missing:
                    verification.pop('summary')
                else:
                    verification['summary'] = summary
                by_path[tool]['verification'] = verification
                original = json.dumps(saved, ensure_ascii=False).encode('utf-8')
                store.write_bytes(original)
                before = store.stat()
                result = json.loads(self.cli('list').stdout)
                rows = {Path(row['path']): row for row in result['tools']}
                valid = isinstance(summary, str) and bool(summary.strip())
                expected = verification if valid else {
                    'status': 'unverified', 'reason': 'incomplete_evidence',
                    'custom_evidence': {'keep': True},
                }
                self.assertEqual(rows[tool], dict(by_path[tool], verification=expected))
                self.assertEqual(result['counts']['verified'], int(valid))
                self.assertEqual(rows[failed], by_path[failed])
                self.assertEqual(rows[unverified], by_path[unverified])
                self.assertEqual(store.read_bytes(), original)
                self.assertEqual(store.stat().st_mtime_ns, before.st_mtime_ns)

    def test_scanning_does_not_launch_unknown_software(self):
        marker = self.work / 'unknown-ran'
        if os.name == 'nt':
            script = self.scan_root / 'unlisted.cmd'
            script.write_text(f'@echo executed>"{marker}"\n', encoding='utf-8')
        else:
            import shlex
            script = self.scan_root / 'unlisted'
            script.write_text(f'#!/bin/sh\necho executed > {shlex.quote(str(marker))}\n', encoding='utf-8')
            script.chmod(0o755)
        self.cli('scan', self.scan_root, '--verify')
        self.assertFalse(marker.exists())
        self.assertEqual(self.rows()[script]['verification']['status'], 'unverified')

    def test_jar_entry_point_is_discovered_without_launching_java(self):
        # Its stem also names a known native CLI, but this entry needs java -jar.
        runnable = self.scan_root / 'python.jar'
        with zipfile.ZipFile(runnable, 'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\r\nMain-Class: View\r\n\r\n')
        with zipfile.ZipFile(self.scan_root / 'library.jar', 'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\r\n\r\n')
        self.cli('scan', self.scan_root, '--verify')
        rows = self.rows()
        self.assertEqual(set(rows), {runnable})
        self.assertEqual(rows[runnable]['invocation']['args'], ['-jar', str(runnable)])
        self.assertEqual(rows[runnable]['verification']['status'], 'unverified')

    def test_disappearance_between_discovery_and_merge_invalidates_evidence(self):
        tool = self.candidate(self.scan_root, 'python')
        shutil.copy2(sys.executable, tool)
        self.cli('scan', self.scan_root, '--verify')
        inventory = load_core()
        discover = inventory.discover

        def discover_then_remove(*args):
            result = discover(*args)
            tool.unlink()
            return result

        response = {'counts': {}, 'errors': []}
        with patch.object(inventory, 'discover', discover_then_remove):
            status = inventory.scan(self.data / 'tools.json', self.scan_root, False, response)
        self.assertNotEqual(status, 0)
        self.assertEqual(response['counts']['marked_missing'], 1)
        self.assertEqual(self.rows()[tool]['presence'], 'missing')
        self.assertEqual(self.rows()[tool]['verification']['status'], 'unverified')

    def test_truncated_version_output_cannot_verify_a_prefix(self):
        inventory = load_core()
        tool = self.candidate(self.scan_root, 'node')

        def output_version(argv, **options):
            options['stdout'].write(b'x' * 8185 + b'\nv1.2.3 invalid\n')
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(inventory.subprocess, 'run', output_version):
            evidence = inventory.probe(tool, self.scan_root, inventory.fingerprint(tool.stat()), 1)
        self.assertEqual(evidence['status'], 'failed')
        self.assertEqual(evidence['reason'], 'unexpected_output')

    def test_configured_data_directory_can_be_a_link(self):
        self.data.mkdir()
        alias = self.work / 'linked agent home'
        link_directory(alias, self.data)
        tool = self.candidate(self.scan_root, 'viewer')
        self.cli('scan', self.scan_root, data=alias)
        self.assertEqual(set(self.rows(data=alias)), {tool})
        self.assertEqual(set(self.rows(data=self.data)), {tool})

    def test_directory_links_stay_outside_the_scan(self):
        outside = self.work / 'outside'
        self.candidate(outside, 'external-only')
        local = self.candidate(self.scan_root, 'local-viewer')
        link = self.scan_root / 'linked'
        link_directory(link, outside)
        self.cli('scan', self.scan_root)
        self.assertEqual(set(self.rows()), {local})


if __name__ == '__main__':
    unittest.main()
