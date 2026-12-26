"""Offline regression: every environment and file fixture is disposable."""
import copy
import importlib.util
import io
import json
import ntpath
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

SCRIPT = Path(__file__).with_name('pi-agent-snapshot.py').resolve()
SPEC = importlib.util.spec_from_file_location('pi_agent_snapshot', SCRIPT)
SNAPSHOT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SNAPSHOT)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'agent'
        self.root.mkdir()
        self.before = self.base / 'before.json'
        self.after = self.base / 'after.json'
        environment = patch.dict(os.environ, {
            'SEEP_AGENT_DIR': str(self.root), 'HOME': str(self.base),
            'USERPROFILE': str(self.base), 'PYTHONDONTWRITEBYTECODE': '1',
            'PYTHONIOENCODING': 'utf-8',
        })
        environment.start()
        self.addCleanup(environment.stop)
        # Any unexpected fallback to the real home fails before disk access.
        home = patch.object(SNAPSHOT.os.path, 'expanduser',
                            side_effect=AssertionError('unexpected user directory lookup'))
        home.start()
        self.addCleanup(home.stop)
        self.add('AGENTS.md', b'baseline')

    def add(self, relative, content=b'fixture'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def run_main(self, *arguments):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = SNAPSHOT.main(list(map(str, arguments)))
        return result, output.getvalue()

    def capture(self, out=None):
        code, output = self.run_main('snapshot', out or self.before)
        self.assertEqual(code, 0, output)
        return json.loads((out or self.before).read_text(encoding='utf-8'))

    def test_unchanged_and_independent_add_modify_delete(self):
        self.capture()
        self.assertEqual(self.run_main('diff', self.before, self.before)[0], 0)
        for operation, label in [('add', '新增'), ('modify', '变更'), ('delete', '删除')]:
            with self.subTest(operation=operation):
                if operation == 'add':
                    self.add('extensions/extra.ts')
                elif operation == 'modify':
                    self.add('AGENTS.md', b'changed!')
                else:
                    (self.root / 'AGENTS.md').unlink()
                self.capture(self.after)
                code, output = self.run_main('diff', self.before, self.after)
                self.assertEqual(code, 1, output)
                self.assertIn(label, output)
                shutil.copyfile(self.after, self.before)

    def test_missing_empty_file_or_unmanaged_only_root(self):
        self.capture()
        original = self.before.read_bytes()
        for kind in ('missing', 'file', 'empty', 'unmanaged'):
            path = self.base / kind
            if kind == 'file':
                path.write_bytes(b'file')
            elif kind != 'missing':
                path.mkdir()
                if kind == 'unmanaged':
                    (path / 'unrelated.txt').write_bytes(b'ignored')
            with self.subTest(kind=kind), patch.dict(os.environ, {'SEEP_AGENT_DIR': str(path)}):
                code, output = self.run_main('snapshot', self.before)
                self.assertEqual(code, 2, output)
                self.assertEqual(self.before.read_bytes(), original)

    def test_scope_matches_install_paths_and_skips_caches(self):
        for name in SNAPSHOT.TARGETS:
            self.add(name)
        for name in ('skills/demo/SKILL.md', 'extensions/cmd-guard/index.ts'):
            self.add(name)
        for name in ('logs/session.json', 'backup-old/mcp.json',
                     'seep-inventory/other.py', 'models.json',
                     'skills/demo/node_modules/lib.js',
                     'extensions/cmd-guard/__pycache__/cache.pyc',
                     'extensions/cmd-guard/.cache/item'):
            self.add(name)
        rows = self.capture()['files']
        self.assertEqual(set(rows), set(SNAPSHOT.TARGETS) | {
            'skills/demo/SKILL.md', 'extensions/cmd-guard/index.ts'})
        self.add('logs/session.json', b'ignored change')
        self.capture(self.after)
        self.assertEqual(self.run_main('diff', self.before, self.after)[0], 0)

    def test_identical_read_failures_never_publish_or_compare(self):
        self.capture()
        original = self.before.read_bytes()
        real_open = open

        def failing_open(path, *args, **kwargs):
            if Path(path) == self.root / 'AGENTS.md':
                raise PermissionError('simulated file read denial')
            return real_open(path, *args, **kwargs)

        with patch('builtins.open', side_effect=failing_open):
            for out in (self.before, self.after):
                self.assertEqual(self.run_main('snapshot', out)[0], 2)
        self.assertEqual(self.before.read_bytes(), original)
        self.assertFalse(self.after.exists())
        self.assertEqual(self.run_main('diff', self.before, self.after)[0], 2)

    def test_root_and_recursive_listing_errors_are_fatal(self):
        self.add('skills/demo/SKILL.md')
        self.capture()
        original = self.before.read_bytes()
        real_scandir = os.scandir
        for denied in (self.root, self.root / 'skills/demo'):
            def failing_scandir(path):
                if Path(path) == denied:
                    raise PermissionError('simulated enumeration denial')
                return real_scandir(path)
            with self.subTest(denied=denied), patch.object(SNAPSHOT.os, 'scandir', failing_scandir):
                self.assertEqual(self.run_main('snapshot', self.before)[0], 2)
                self.assertEqual(self.before.read_bytes(), original)

    def test_atomic_output_failure_keeps_valid_file_and_cleans_temp(self):
        self.capture()
        original = self.before.read_bytes()
        for target in ('replace', 'fsync'):
            with self.subTest(target=target), patch.object(SNAPSHOT.os, target, side_effect=OSError('write failure')):
                self.assertEqual(self.run_main('snapshot', self.before)[0], 2)
                self.assertEqual(self.before.read_bytes(), original)
                self.assertEqual(list(self.base.glob('.pi-snapshot-*')), [])
        self.assertEqual(self.run_main('snapshot', self.base / 'missing/out.json')[0], 2)

    def test_output_cannot_overwrite_managed_content(self):
        target = self.root / 'AGENTS.md'
        self.assertEqual(self.run_main('snapshot', target)[0], 2)
        self.assertEqual(target.read_bytes(), b'baseline')
        self.assertEqual(self.run_main('snapshot', self.root / 'skills/new.json')[0], 2)

    def test_invalid_json_legacy_and_missing_inputs(self):
        for raw in ('', '{', 'null', '[]', '{}',
                    '{"AGENTS.md": {"sha": "ERR", "size": 0}}',
                    '{"schema_version": 2, "schema_version": 2}'):
            with self.subTest(raw=raw):
                self.before.write_text(raw, encoding='utf-8')
                code, output = self.run_main('diff', self.before, self.before)
                self.assertEqual(code, 2, output)
                self.assertNotIn('无漂移', output)
        self.before.write_bytes(bytes([255]))
        self.assertEqual(self.run_main('diff', self.before, self.before)[0], 2)
        self.assertEqual(self.run_main('diff', self.before, self.after)[0], 2)

    def test_ctime_interfaces_and_read_time_mutations(self):
        info = os.lstat(self.root / 'AGENTS.md')
        fields = {name: getattr(info, name) for name in
                  ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_mode')}
        path_info = SimpleNamespace(**fields, st_ctime_ns=1798241902640217800)
        fd_info = SimpleNamespace(**fields, st_ctime_ns=1798241902676360200)
        with patch.object(SNAPSHOT, 'inspect', return_value=path_info):
            with patch.object(SNAPSHOT.os, 'fstat', return_value=fd_info):
                row = SNAPSHOT.fingerprint(str(self.root / 'AGENTS.md'))
        self.assertEqual(row['size'], len(b'baseline'))
        self.assertEqual(len(row['sha']), 64)
        for interface in ('path', 'fd'):
            for field in ('st_ctime_ns', 'st_mtime_ns', 'st_ino', 'st_size'):
                changed = copy.copy(path_info if interface == 'path' else fd_info)
                setattr(changed, field, getattr(changed, field) + 10)
                observations = [path_info, changed if interface == 'path' else path_info]
                descriptors = [fd_info, changed if interface == 'fd' else fd_info]
                with self.subTest(interface=interface, field=field):
                    with patch.object(SNAPSHOT, 'inspect', side_effect=observations):
                        with patch.object(SNAPSHOT.os, 'fstat', side_effect=descriptors):
                            with self.assertRaises(SNAPSHOT.SnapshotError):
                                SNAPSHOT.fingerprint(str(self.root / 'AGENTS.md'))

    def test_windows_cross_volume_and_case_alias_output_bounds(self):
        # Pure ntpath fixtures never access these drive names.
        with patch.object(ntpath, 'realpath', side_effect=ntpath.normpath):
            self.assertFalse(SNAPSHOT.output_in_scope('C:/agent', 'D:/lab/out.json', ntpath))
            self.assertFalse(SNAPSHOT.output_in_scope('C:/agent', 'C:/lab/out.json', ntpath))
            for destination in ('c:/AGENT/agents.MD', 'c:/AGENT/TOOLS.JSON',
                                'C:/agent/SEEP-INVENTORY/TOOL_INVENTORY.PY',
                                'c:/AGENT/SKILLS/new.json',
                                'c:/agent/EXTENSIONS/new/file.json'):
                self.assertTrue(SNAPSHOT.output_in_scope('C:/agent', destination, ntpath))
        if os.name == 'nt':
            original = (self.root / 'AGENTS.md').read_bytes()
            self.assertEqual(self.run_main('snapshot', str(self.root / 'agents.MD'))[0], 2)
            self.assertEqual((self.root / 'AGENTS.md').read_bytes(), original)
            self.assertEqual(self.run_main('snapshot', str(self.root / 'TOOLS.JSON'))[0], 2)
            self.assertFalse((self.root / 'tools.json').exists())

    def test_incomparable_documents_and_invalid_rows(self):
        valid = self.capture()
        bad = []
        for key, value in (('schema_version', 1), ('schema_version', True),
                           ('schema_version', 999), ('files', {}), ('root', 'relative'),
                           ('scope', {})):
            doc = copy.deepcopy(valid)
            doc[key] = value
            bad.append(doc)
        for path in ('../AGENTS.md', '/AGENTS.md', 'logs/session',
                     'skills/../AGENTS.md', 'skills/.cache/file'):
            doc = copy.deepcopy(valid)
            doc['files'] = {path: valid['files']['AGENTS.md']}
            bad.append(doc)
        for row in ({'sha': 'ERR', 'size': 0}, {'sha': 'a' * 16, 'size': 0},
                    {'sha': 'a' * 64, 'size': True}, {'sha': 'a' * 64, 'size': -1},
                    {'sha': 'a' * 64}, None):
            doc = copy.deepcopy(valid)
            doc['files']['AGENTS.md'] = row
            bad.append(doc)
        for index, doc in enumerate(bad):
            with self.subTest(index=index):
                self.after.write_text(json.dumps(doc), encoding='utf-8')
                for first in (self.before, self.after):
                    code, output = self.run_main('diff', first, self.after)
                    self.assertEqual(code, 2, output)
                    self.assertNotIn('无漂移', output)
        other = copy.deepcopy(valid)
        other['root'] = os.path.normcase(str(self.base / 'other-agent'))
        self.after.write_text(json.dumps(other), encoding='utf-8')
        self.assertEqual(self.run_main('diff', self.before, self.after)[0], 2)

    def test_cli_return_codes_use_only_disposable_environment(self):
        def cli(*arguments):
            return subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', str(SCRIPT), *map(str, arguments)],
                                  capture_output=True, text=True, encoding='utf-8', timeout=15,
                                  cwd=self.base)
        self.assertEqual(cli('snapshot', self.before).returncode, 0)
        self.assertEqual(cli('diff', self.before, self.before).returncode, 0)
        self.add('AGENTS.md', b'changed!')
        self.assertEqual(cli('snapshot', self.after).returncode, 0)
        self.assertEqual(cli('diff', self.before, self.after).returncode, 1)
        self.assertEqual(cli('diff', self.before, self.base / 'missing.json').returncode, 2)
        self.assertEqual(cli('snapshot').returncode, 2)

    def test_powershell_parser_and_actual_calls(self):
        shells = list(dict.fromkeys(filter(None, map(shutil.which, ('pwsh', 'powershell')))))
        if not shells:
            self.skipTest('PowerShell unavailable')
        source = SCRIPT.with_name('dsh-isolated-setup.ps1')
        text = source.read_text(encoding='utf-8-sig')
        # Require both end markers before executing any isolated excerpt.
        before = text[text.index('$before = Join-Path $LabDir'):
                      text.index('# ---------------------------------------------------------------- 3.')]
        after = text[text.index('$after = Join-Path $LabDir'):
                     text.index('# ---------------------------------------------------------------- 汇总')]
        split = after.rfind('$global:LASTEXITCODE = 2')
        self.assertGreater(split, 0)
        fixture = self.base / 'setup'
        fixture.mkdir()
        log = self.base / 'calls.txt'
        stub = fixture / 'pi-agent-snapshot.py'
        stub.write_text('''import os, sys
from pathlib import Path
args = sys.argv[1:]
phase = 'DIFF' if args[0] == 'diff' else Path(args[1]).stem.split('-')[-1].upper()
with open(os.environ['CALL_LOG'], 'a') as log:
    print(phase, file=log)
code = int(os.environ[phase + '_CODE'])
if phase != 'DIFF' and code == 0:
    Path(args[1]).write_text(phase)
if phase == 'DIFF' and [Path(p).read_text() for p in args[1:]] != ['BEFORE', 'AFTER']:
    code = 99
if code:
    print('simulated failure', file=sys.stderr)
sys.exit(code)
''', encoding='utf-8')

        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"

        cases = [(0, 0, n, None, n, 3) for n in (0, 1, 2)]
        cases += [(0, 0, 17, None, 2, 3)]
        cases += [(n, 0, 0, None, 2, 1) for n in (1, 2)]
        cases += [(0, n, 0, None, 2, 2) for n in (1, 2)]
        cases += [(0, 0, 0, phase, 2, count) for phase, count in
                  (('before', 0), ('after', 1), ('diff', 2))]
        for shell in shells:
            parse = ('$tokens=$null; $errors=$null; '
                     '[void][System.Management.Automation.Language.Parser]::ParseFile('
                     + quote(source) + ', [ref]$tokens, [ref]$errors); '
                     'if ($errors.Count) { $errors | Out-String | Write-Output; exit 1 }; exit 0')
            parsed = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', parse],
                                    capture_output=True, timeout=15, cwd=self.base)
            self.assertEqual(parsed.returncode, 0, parsed.stdout + parsed.stderr)
            fragments = [('before', before), ('after', after[:split]), ('diff', after[split:])]
            harness = self.base / 'calls.ps1'
            outputs = [self.base / f'pi-agent-{phase}.json' for phase in ('before', 'after')]
            for bc, ac, dc, missing, expected, count in cases:
                with self.subTest(shell=shell, before=bc, after=ac, diff=dc, missing=missing):
                    log.write_text('', encoding='utf-8')
                    for path in outputs:
                        path.write_text('stale', encoding='utf-8')
                    lines = ["$ErrorActionPreference = 'Continue'",
                             '$LASTEXITCODE = 77',  # Simulate a script-local shadow.
                             'function Fail2($m) { Write-Output $m }',
                             '$LabDir = ' + quote(self.base), '$ScriptDir = ' + quote(fixture)]
                    for phase, fragment in fragments:
                        program = self.base / 'absent.exe' if missing == phase else sys.executable
                        lines.extend(['$py = ' + quote(program), fragment])
                    lines.append('exit $drift')
                    harness.write_text('\n'.join(lines), encoding='utf-8-sig')
                    env = dict(os.environ, CALL_LOG=str(log), BEFORE_CODE=str(bc),
                               AFTER_CODE=str(ac), DIFF_CODE=str(dc), PYTHONNOUSERSITE='1')
                    result = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-File', str(harness)],
                                            capture_output=True, timeout=15, cwd=self.base, env=env)
                    calls = log.read_text(encoding='utf-8').splitlines()
                    self.assertEqual(calls, ['BEFORE', 'AFTER', 'DIFF'][:count], result.stderr)
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    if bc or missing == 'before':
                        self.assertEqual(outputs[0].read_text(), 'stale')
                    if bc or ac or missing in ('before', 'after'):
                        self.assertEqual(outputs[1].read_text(), 'stale')
