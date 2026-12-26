"""Exercise only temporary installer copies, synthetic ZIPs and fake commands."""

import importlib.util
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

# Python -I deliberately excludes the script directory from the import path.
spec = importlib.util.spec_from_file_location('fixture', Path(__file__).with_name('test_kettu_python_preflight.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


NPM = r"""@echo off
if not "%*"=="run build" exit /b 99
>>build-calls echo called
if "%OUTPUT%"=="none" exit /b 0
mkdir build\src
if "%OUTPUT%"=="empty" (
    type nul >build\src\index.js
) else (
    echo fixture>build\src\index.js
)
exit /b %BUILD_RC%
"""


class NodeOnly(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=fixture.ROOT, prefix='node only ')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.helper = self.root / 'setup/dependency_integrity.py'
        self.helper.parent.mkdir()
        shutil.copyfile(fixture.ROOT / 'setup/dependency_integrity.py', self.helper)
        self.safe = self.root / 'Tool/mcp/Tool/safe'
        self.folders = [self.safe / name for name in ('js-reverse-mcp', 'playwright-mcp')]
        for folder in self.folders:
            folder.mkdir(parents=True)
            with ZipFile(folder / 'node_modules.zip', 'w') as archive:
                archive.writestr('node_modules/stub/package.json', fixture.STUB_PACKAGE)
                archive.writestr('node_modules/stub/data', 'fixture')

    def run_helper(self, *args):
        return subprocess.run([sys.executable, '-I', '-B', str(self.helper), *args], cwd=self.root,
                              capture_output=True, text=True, timeout=10)

    def test_node_only_excludes_windows_package(self):
        self.assertNotEqual(self.run_helper().returncode, 0)
        for expected in ('OK 4', 'OK 0'):
            result = self.run_helper('--node-only')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), expected)
        self.assertFalse((self.safe / 'ida-pro-mcp').exists())
        for folder in self.folders:
            self.assertEqual((folder / 'node_modules/stub/data').read_bytes(), b'fixture')

    def test_reject_bad_metadata_before_publishing_any_files(self):
        for raw in ('not json', '{}', '[]', '{"name":"stub","version":"latest"}',
                    '{"name":"stub","version":"1.0.0","version":"1.0.1"}'):
            with self.subTest(raw=raw):
                with ZipFile(self.folders[1] / 'node_modules.zip', 'w') as archive:
                    archive.writestr('stub/package.json', raw)
                self.assertNotEqual(self.run_helper('--node-only').returncode, 0)
                self.assertFalse((self.folders[0] / 'node_modules').exists())

    def test_lock_mismatch_missing_dependency_and_optional(self):
        for entry in ('"stub":{"version":"2.0.0"}', '"absent":{"version":"1.0.0"}'):
            lock = self.folders[1] / 'package-lock.json'
            lock.write_text('{"dependencies":{' + entry + '}}', encoding='utf8')
            self.assertNotEqual(self.run_helper('--node-only').returncode, 0)
            self.assertFalse((self.folders[0] / 'node_modules').exists())
        lock.write_text('{"packages":{"node_modules/stub":{"version":"1.0.0"},'
                        '"node_modules/extra":{"version":"2.0.0","optional":true}}}', encoding='utf8')
        self.assertEqual(self.run_helper('--node-only').returncode, 0)
        # 离线归档按运行时依赖打包：仅开发依赖允许整目录不带根 package.json，
        # 但存在时必须与锁定版本一致（对应 chrome-devtools-frontend 实例）。
        lock.write_text('{"packages":{"node_modules/stub":{"version":"1.0.0"},'
                        '"node_modules/vendored":{"version":"1.0.0","dev":true}}}', encoding='utf8')
        self.assertEqual(self.run_helper('--node-only').returncode, 0)
        with ZipFile(self.folders[1] / 'node_modules.zip', 'a') as archive:
            archive.writestr('node_modules/vendored/package.json',
                             '{"name":"vendored","version":"2.0.0"}')
        self.assertNotEqual(self.run_helper('--node-only').returncode, 0)

    def test_missing_archive_even_with_existing_directory(self):
        first, second = self.folders
        (second / 'node_modules').mkdir()
        (second / 'node_modules.zip').unlink()
        result = self.run_helper('--node-only')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(second.name, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertFalse((first / 'node_modules').exists())


class Integrity:
    run_cli = fixture.Preflight.run_cli
    summary = fixture.Preflight.summary

    def setUp(self):
        fixture.Preflight.setUp(self)
        self.safe = self.root / 'Tool/mcp/Tool/safe'
        self.js = self.safe / 'js-reverse-mcp'
        self.pw = self.safe / 'playwright-mcp'
        self.venv = self.safe / 'ida-pro-mcp'
        self.index = self.js / 'build/src/index.js'
        self.zip = self.pw / 'node_modules.zip'
        self.modules = self.pw / 'node_modules'
        self.env.update(BUILD_RC='0', OUTPUT='file')
        (self.root / 'ready').touch()
        (self.root / 'bin/npm.cmd').write_text(NPM, encoding='ascii')

    def extract(self, success=True):
        result = subprocess.run([self.shell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                 'Bypass', '-File', 'setup/extract-deps.ps1'],
                                env={**self.env, 'SEEP_PYTHON': sys.executable}, cwd=self.root,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=20)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout)
        if success:
            self.assertRegex(result.stdout, rb'\[(OK|SKIP)\]')
        else:
            self.assertIn(b'[FAIL]', result.stdout)
            self.assertNotIn(b'[OK]', result.stdout)
            self.assertNotIn(b'[SKIP]', result.stdout)
        self.assertFalse(list(self.safe.glob('.deps-*')))
        return result.stdout

    def test_fill_only_missing_then_skip(self):
        self.modules.mkdir()
        marker = self.js / 'node_modules/stub/package.json'
        stamp = marker.stat().st_mtime_ns
        private = marker.with_name('personal')
        private.write_bytes(b'mine')
        self.assertIn(b'[OK]', self.extract())
        self.assertEqual(marker.stat().st_mtime_ns, stamp)
        self.assertEqual(private.read_bytes(), b'mine')
        self.assertEqual(marker.with_name('file.txt').read_bytes(), b'fixture')
        self.assertTrue((self.venv / '.venv/Scripts/python.exe').is_file())
        payload = self.modules / 'stub/file.txt'
        self.assertEqual(payload.read_bytes(), b'fixture')
        stamp = payload.stat().st_mtime_ns
        self.assertIn(b'[SKIP]', self.extract())
        self.assertEqual(payload.stat().st_mtime_ns, stamp)
        payload.write_bytes(b'private')  # same size as fixture
        self.extract(False)
        self.assertEqual(payload.read_bytes(), b'private')
        payload.unlink()
        self.extract()
        self.assertEqual(payload.read_bytes(), b'fixture')

    def test_flat_and_scoped(self):
        with ZipFile(self.zip, 'w') as archive:
            archive.writestr(r'@scope\stub\package.json', '{"name":"@scope/stub","version":"1.0.0"}')
        with ZipFile(self.venv / 'venv.zip', 'w') as archive:
            archive.writestr('pyvenv.cfg', 'fixture')
            archive.writestr('Scripts/python.exe', 'fixture')
        self.extract()
        self.assertTrue((self.modules / '@scope/stub/package.json').is_file())
        self.assertTrue((self.venv / '.venv/pyvenv.cfg').is_file())

    def test_helper_must_return_both_success_code_and_count(self):
        helper = self.root / 'setup/dependency_integrity.py'
        for body in ["print('OK 0')\nraise SystemExit(19)", "print('OK')", "pass"]:
            with self.subTest(body=body):
                helper.write_text(body, encoding='ascii')
                self.extract(False)

    def test_late_corruption_never_publishes_partial_results(self):
        archive = self.venv / 'venv.zip'
        original = archive.read_bytes()
        archive.write_bytes(original.replace(b'fixture', b'changed', 1))
        self.extract(False)
        self.assertFalse((self.js / 'node_modules/stub/file.txt').exists())
        self.assertFalse(self.modules.exists())
        archive.write_bytes(original)
        self.extract()

    def test_missing_archive_and_missing_markers(self):
        self.zip.unlink()
        self.extract(False)
        self.run_cli('SkipSkills', error='extract-deps.ps1')
        for member, content in [('node_modules/', ''), ('node_modules/stub/package.json', ''),
                                ('node_modules/node_modules/stub/package.json', '{}'),
                                ('other/node_modules/stub/package.json', '{}')]:
            with self.subTest(member=member):
                with ZipFile(self.zip, 'w') as archive:
                    archive.writestr(member, content)
                self.extract(False)
        self.assertFalse(self.modules.exists())

    def test_unsafe_members(self):
        link = ZipInfo('node_modules/link')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for member in ['node_modules/../escape', r'node_modules\..\escape', '/absolute',
                       'node_modules/C:/escape', 'node_modules/NUL.txt', 'node_modules/x:stream',
                       'node_modules/Stub/PACKAGE.JSON', 'sibling/file', link]:
            with self.subTest(member=member):
                with ZipFile(self.zip, 'w') as archive:
                    archive.writestr('node_modules/stub/package.json', fixture.STUB_PACKAGE)
                    archive.writestr(member, 'bad')
                self.extract(False)
                self.assertFalse((self.pw / 'escape').exists())
                self.assertFalse(self.modules.exists())

    def test_existing_junction_is_rejected(self):
        import _winapi
        outside = self.root / 'personal'
        outside.mkdir()
        self.modules.mkdir()
        junction = self.modules / 'stub'
        _winapi.CreateJunction(str(outside), str(junction))
        try:
            self.extract(False)
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            junction.rmdir()

    def need_build(self):
        self.index.unlink()
        self.index.parent.rmdir()
        self.index.parent.parent.rmdir()
        (self.js / 'package.json').write_bytes(b'{}')

    def test_failed_build_with_output_then_retry(self):
        self.need_build()
        self.run_cli('SkipSkills', BUILD_RC='23', error='npm run build')
        self.assertFalse(self.index.exists())
        self.assertEqual(len(list(self.js.glob('.failed-build-*/src/index.js'))), 1)
        self.run_cli('SkipSkills')
        self.assertTrue(self.index.is_file())
        self.run_cli('SkipSkills')
        self.assertEqual((self.js / 'build-calls').read_text().splitlines(), ['called', 'called'])

    def test_success_code_without_valid_output(self):
        self.need_build()
        for output in ['none', 'empty']:
            with self.subTest(output=output):
                self.run_cli('SkipSkills', OUTPUT=output, error='index.js')
                self.assertFalse(self.index.exists())
        (self.root / 'bin/npm.cmd').unlink()
        self.run_cli('SkipSkills', error='npm')

    def test_stale_and_personal_build_preserved(self):
        (self.js / 'src').mkdir()
        (self.js / 'src/input').write_bytes(b'new')
        os.utime(self.index, (1000000000, 1000000000))
        self.run_cli('SkipSkills', error='input')
        self.assertEqual(self.index.read_bytes(), b'fixture')
        self.index.rename(self.index.with_name('personal'))
        self.run_cli('SkipSkills', error='index.js')
        self.assertEqual(self.index.with_name('personal').read_bytes(), b'fixture')
        self.assertFalse((self.js / 'build-calls').exists())

    def test_skip_does_not_extract_or_build(self):
        self.need_build()
        self.modules.mkdir()
        (self.pw / 'cli.js').write_bytes(b'fixture')
        self.zip.write_bytes(b'invalid')
        (self.root / 'setup/dependency_integrity.py').unlink()
        self.run_cli('SkipDeps', 'SkipSkills')
        self.assertEqual(self.summary()['mcp_services'], ['seep'])
        self.assertFalse((self.js / 'build-calls').exists())
        self.assertFalse((self.js / 'node_modules/stub/file.txt').exists())
        self.assertEqual(list(self.modules.iterdir()), [])
        self.assertFalse((self.venv / '.venv').exists())


@unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows PowerShell unavailable')
class WindowsPowerShell(Integrity, unittest.TestCase):
    shell = shutil.which('powershell.exe')


@unittest.skipUnless(os.name == 'nt' and shutil.which('pwsh.exe'), 'PowerShell 7 unavailable')
class PowerShell7(Integrity, unittest.TestCase):
    shell = shutil.which('pwsh.exe')


if __name__ == '__main__':
    unittest.main()
