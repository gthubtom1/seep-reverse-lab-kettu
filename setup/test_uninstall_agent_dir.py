"""Offline uninstall checks on script copies and synthetic agent directories only."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SETUP = Path(__file__).resolve().parent
BASH = shutil.which("bash")
if os.name == "nt" and shutil.which("git"):
    git_bash = Path(shutil.which("git")).parent.parent / "bin/bash.exe"
    if git_bash.is_file():
        BASH = str(git_bash)
PWSH = shutil.which("pwsh")
WINDOWS_PS = shutil.which("powershell")

MOCK_HELPER = """import json, os, sys

assert sys.flags.isolated and sys.dont_write_bytecode
with open(os.environ['CALLS'], 'a', encoding='utf-8') as log:
    print(json.dumps(sys.argv[1:]), file=log)
if sys.argv[1] == 'recover':
    sys.exit(int(os.environ.get('RECOVER_CODE', '0')))
if '--apply' in sys.argv:
    sys.exit(int(os.environ.get('APPLY_CODE', '0')))
if os.environ.get('PREVIEW'):
    print(os.environ['PREVIEW'])
sys.exit(int(os.environ.get('PREVIEW_CODE', '0')))
"""


def snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() if p.is_file() else None
            for p in folder.rglob("*")}


class UninstallCases:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=SETUP.parent, suffix=".tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.caller = self.root / "caller (test)"
        self.caller.mkdir()
        home = self.root / "home"
        profile = self.root / "profile"
        home.mkdir()
        profile.mkdir()
        self.default = (profile if self.ps else home) / ".pi/agent"
        self.pi = self.caller / "Pi (other)"
        self.seep = self.caller / "backup-Seep (active) [A]"
        for agent in (self.default, self.pi, self.seep):
            agent.mkdir(parents=True)
            (agent / "lab-mode.flag").write_bytes(agent.name.encode() + b"\r\n")
            (agent / "personal.bin").write_bytes(b"\x00\xff\n")

        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")
                    if k in os.environ}
        self.env.update(HOME=str(home), USERPROFILE=str(profile), DSH_HOME=str(self.root / "dsh"),
                        TMP=str(self.root), TEMP=str(self.root), APPDATA=str(profile),
                        LOCALAPPDATA=str(profile), PSModuleAnalysisCachePath=str(self.root / "cache"),
                        POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off",
                        PYTHONNOUSERSITE="1", PATH=str(Path(sys.executable).parent))
        setup = self.root / "copy (test)" / "setup"
        setup.mkdir(parents=True)
        self.prompts = setup.parent / "Tool/prompts"
        (self.prompts / "extensions").mkdir(parents=True)
        if self.ps:
            script = shutil.copyfile(SETUP / "uninstall.ps1", setup / "uninstall.ps1")
            self.command = [self.ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(script)]
            self.dry, self.yes, self.restore = "-DryRun", "-Yes", "-Restore"
        else:
            script = setup / "uninstall.sh"
            script.write_bytes((SETUP / script.name).read_bytes().replace(b"\r\n", b"\n"))
            self.command = [BASH, "--noprofile", "--norc", "-c",
                            'export PATH="/usr/bin:/bin:$PATH"\nexec bash "$@"', "bash", script.as_posix()]
            self.dry, self.yes, self.restore = "--dry-run", "--yes", "--restore"

    def invoke(self, *args, invalid=False, answer=None):
        command = self.command.copy()
        if self.ps and answer is not None:
            command.remove("-NonInteractive")
        result = subprocess.run([*command, *args], cwd=self.caller, env=self.env,
                                timeout=30, input=(answer or "").encode(), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        output = result.stdout.decode("utf-8-sig", errors="replace")
        error = result.stderr.decode("utf-8-sig", errors="replace")
        self.assertEqual(result.returncode != 0, invalid, output + error)
        if not invalid:
            self.assertFalse(error, error)
            self.assertNotIn("[FAIL]", output)
        return output

    def agents(self):
        return {agent: snapshot(agent) for agent in (self.default, self.pi, self.seep)}

    def test_real_receipt_snapshot_roundtrip(self):
        setup = Path(self.command[-1]).parent
        helper = shutil.copyfile(SETUP / 'install_receipt.py', setup / 'install_receipt.py')
        shutil.copyfile(SETUP / 'mcp-merge.py', setup / 'mcp-merge.py')
        snap = shutil.copyfile(SETUP / 'pi-agent-snapshot.py', setup / 'pi-agent-snapshot.py')
        self.env.update(SEEP_AGENT_DIR=str(self.seep), PI_CODING_AGENT_DIR=str(self.pi))

        def run(script, *args, code=0, payload=b''):
            result = subprocess.run([sys.executable, '-IB', script, *args], cwd=self.caller,
                                    env=self.env, capture_output=True, timeout=15, input=payload)
            self.assertEqual(result.returncode, code, result.stderr)

        source = self.prompts.parent
        example = source / 'skill/demo/first'
        example.parent.mkdir(parents=True)
        example.write_bytes(b'owned')
        install = ['pi', '--agent', self.seep, '--source', source]
        run(helper, *install)
        example.rename(example.with_name('second'))
        run(helper, *install)
        run(helper, 'config', '--agent', self.seep,
            payload=b'{"mcpServers":{"example":{"command":"inert"}},"packages":["npm:test"]}')
        folder = self.seep / 'skills/demo'
        self.assertFalse((folder / 'first').exists())
        (folder / 'local').write_bytes(b'user')
        run(snap, 'snapshot', 'before.json')
        before = self.agents()
        self.invoke(self.dry)
        self.assertEqual(before, self.agents())
        self.invoke(self.yes)
        self.assertFalse((folder / 'second').exists())
        self.assertEqual(json.loads((self.seep / 'mcp.json').read_bytes())['mcpServers'], {})
        self.assertEqual(json.loads((self.seep / 'settings.json').read_bytes())['packages'], [])
        self.assertEqual((folder / 'local').read_bytes(), b'user')
        run(snap, 'snapshot', 'removed.json')
        run(snap, 'diff', 'before.json', 'removed.json', code=1)
        backup, = self.seep.glob('backup-uninstall-*')
        self.invoke(self.restore, str(backup))
        self.assertEqual((folder / 'second').read_bytes(), b'owned')
        run(snap, 'snapshot', 'restored.json')
        run(snap, 'diff', 'before.json', 'restored.json')
        self.assertEqual(snapshot(self.pi), before[self.pi])

    def setup_helper(self):
        self.calls = self.root / "calls.jsonl"
        self.helper = Path(self.command[-1]).with_name("install_receipt.py")
        self.helper.write_text(MOCK_HELPER, encoding="utf-8")
        self.env.update(SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi),
                        CALLS=str(self.calls), PREVIEW="owned (one) [A]\nempty folder")

    def setup_receipt(self):
        self.setup_helper()
        self.receipt = self.seep / ".seep-install-receipt.json"
        self.receipt.write_text(json.dumps({
            "schema_version": 1, "scope": "pi", "root": os.path.normcase(str(self.seep.resolve())),
            "entries": {"owned (one) [A]": {"kind": "dir"}, "empty folder": {"kind": "dir"}},
        }), encoding="utf-8")
        for name in ("owned (one) [A]", "empty folder", "backup-old"):
            (self.seep / name).mkdir()
        (self.seep / "mcp.json").write_bytes(b'{"mcpServers":{"seep":{"args":["seep_mcp_server.py"]}}}')
        (self.seep / "settings.json").write_bytes(b'{"packages":["npm:pi-open-tui"]}')
        (self.seep / "tools.json").write_bytes(b'{}')
        self.before_receipt = self.agents()

    def helper_calls(self):
        calls = [json.loads(line) for line in self.calls.read_text(encoding="utf-8").splitlines()]
        self.calls.unlink()
        return calls

    def check_calls(self, *options, apply=False):
        calls = self.helper_calls()
        self.assertEqual(len(calls), 2 if apply else 1, calls)
        for index, args in enumerate(calls):
            self.assertEqual(args[:2], ["remove", "--agent"])
            self.assertTrue(Path(args[2]).is_absolute())
            self.assertEqual(Path(args[2]), self.seep)
            self.assertEqual(args[3:], list(options) + (["--apply"] if index else []))
        self.assertEqual(self.agents(), self.before_receipt)

    def test_recovery_journal_routes_preview_and_apply_to_helper(self):
        self.setup_helper()
        before = self.agents()
        for name in ("backup-pi-abcdef012345", "renamed (copy) [A]"):
            backup = self.caller / name
            backup.mkdir()
            (backup / ".seep-recovery.json").write_bytes(b'{}')
            (backup / "personal.bin").write_bytes(b"must not be copied")
            for dry in (True, False):
                with self.subTest(backup=name, dry=dry):
                    flags = [self.dry] if dry else []
                    self.invoke(*flags, self.restore, name + "/")
                    call, = self.helper_calls()
                    self.assertEqual(call[:2], ["recover", "--agent"])
                    self.assertEqual(Path(call[2]), self.seep)
                    self.assertEqual(call[3], "--backup")
                    self.assertEqual(Path(call[4]), backup)
                    self.assertEqual(call[5:], [] if dry else ["--apply"])
                    self.assertEqual(self.agents(), before)

    def test_recovery_missing_journal_stops_all_new_backup_names(self):
        self.setup_helper()
        before = self.agents()
        for scope in ("pi", "uninstall", "kettu-bot"):
            backup = self.caller / ("backup-" + scope + "-012345abcdef")
            backup.mkdir()
            (backup / "personal.bin").write_bytes(b"must not be copied")
            with self.subTest(scope=scope):
                self.invoke(self.restore, backup.name, invalid=True)
                self.invoke(self.dry, self.restore, backup.name, invalid=True)
                self.assertFalse(self.calls.exists())
                self.assertEqual(self.agents(), before)

    def test_recovery_failure_never_copies_journal_or_payload(self):
        self.setup_receipt()
        backup = self.caller / "backup-uninstall-012345abcdef"
        backup.mkdir()
        journal = backup / ".seep-recovery.json"
        journal.write_bytes(b'{')
        (backup / "personal.bin").write_bytes(b"must not be copied")
        self.env["RECOVER_CODE"] = "9"  # Simulate the helper rejecting the journal.
        self.invoke(self.restore, str(backup), invalid=True)
        call, = self.helper_calls()
        self.assertEqual(call[0], "recover")
        self.assertEqual(self.agents(), self.before_receipt)
        self.helper.unlink()
        self.invoke(self.restore, str(backup), invalid=True)
        self.assertEqual(self.agents(), self.before_receipt)
        journal.unlink()
        journal.mkdir()
        self.invoke(self.restore, str(backup), invalid=True)
        self.assertEqual(self.agents(), self.before_receipt)

    def test_receipt_preview_and_keep_options(self):
        self.setup_receipt()
        skills = "-KeepSkills" if self.ps else "--keep-skills"
        prompts = "-KeepPrompts" if self.ps else "--keep-prompts"
        output = self.invoke(self.dry, self.yes, skills)
        self.assertIn("owned (one) [A]", output)
        self.assertIn("empty folder", output)
        self.assertNotIn("lab-mode.flag", output)
        self.check_calls("--keep-skills")
        self.invoke(self.yes, skills, prompts, "-Purge" if self.ps else "--purge")
        self.check_calls("--keep-skills", "--keep-prompts", apply=True)
        self.invoke(self.dry, *(["-KeepMcp", "-KeepPackages"] if self.ps else ["--keep-mcp", "--keep-packages"]))
        self.check_calls("--keep-mcp", "--keep-packages")

    def test_receipt_interactive_confirmation_and_empty_preview(self):
        self.setup_receipt()
        self.invoke(answer="no\n")
        self.check_calls()
        self.invoke(answer="yes\n")
        self.check_calls(apply=True)
        self.env["PREVIEW"] = ""
        self.invoke(self.yes)
        self.check_calls()

    def test_receipt_errors_never_run_legacy_cleanup(self):
        self.setup_receipt()
        self.env["PREVIEW_CODE"] = "7"  # Partial stdout followed by failure.
        self.invoke(self.yes, invalid=True)
        self.check_calls()
        self.env.update(PREVIEW_CODE="0", APPLY_CODE="8")
        self.invoke(self.yes, invalid=True)
        self.check_calls(apply=True)
        self.helper.unlink()
        self.invoke(self.yes, invalid=True)
        self.assertEqual(self.agents(), self.before_receipt)

    def test_invalid_receipt_type_stops_before_legacy_cleanup(self):
        self.setup_receipt()
        self.receipt.unlink()
        self.receipt.mkdir()
        before = self.agents()
        self.invoke(self.yes, invalid=True)
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.agents(), before)

    def check_unowned(self, selected, *options, excluded=()):
        before = self.agents()
        for mode in (self.dry, self.yes):
            output = self.invoke(mode, *options)
            self.assertIn(selected.name, output)
            self.assertIn("无安装收据", output)
            for name in ("lab-mode.flag", *excluded):
                self.assertNotIn(name, output)
            self.assertEqual(self.agents(), before, output)

    def test_legacy_keeps_same_name_skill_and_unlisted_children(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name)
        source = self.prompts.parent / "skill/demo"
        installed = self.seep / "skills/demo"
        for folder in (source, installed):
            folder.mkdir(parents=True)
            (folder / "example.txt").write_bytes(b"same")
        (installed / "personal.txt").write_bytes(b"local")
        self.check_unowned(self.seep, excluded=("demo",))

    def check_legacy_restore(self, selected, files):
        # Simulate a backup made by an older version, independently of uninstall.
        backup = selected / "backup-uninstall-20261011-120000"
        for name, data in files.items():
            dest = backup / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        before = self.agents()
        relative = Path(os.path.relpath(backup, self.caller)).as_posix() + "/"
        preview = self.invoke(self.dry, self.restore, relative)
        for name in files:
            self.assertIn(Path(name).name, preview)
        self.assertEqual(self.agents(), before)
        output = self.invoke(self.restore, relative)
        for name, data in files.items():
            before[selected][Path(name)] = data
        self.assertEqual(self.agents(), before, output)

    def test_both_prefer_relative_seep(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi))
        (self.seep / "extensions").mkdir()
        for name in ("extensions/marker (test) [1].ts", "AGENTS.md", "SYSTEM.md"):
            for folder in (self.prompts, self.seep):
                (folder / name).write_bytes(name.encode() + b"\x00\r\n")
        self.check_unowned(self.seep, excluded=("AGENTS.md", "SYSTEM.md", "marker (test) [1].ts"))
        self.check_legacy_restore(self.seep, {
            "extensions/marker (test) [1].ts": b"older version\x00\r\n",
            "AGENTS.md": b"old agent file", "SYSTEM.md": b"old system file",
            "lab-mode.flag": b"old flag",
        })

    def test_preserve_user_files(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name)
        (self.seep / "extensions").mkdir()
        (self.seep / "extensions/personal.ts").write_bytes(b"personal")
        for name in ("extensions/edited.ts", "AGENTS.md", "SYSTEM.md"):
            (self.prompts / name).write_bytes(b"test\x00a\n")
            (self.seep / name).write_bytes(b"test\x00b\n")
        for name, linked in (("source.ts", self.prompts), ("target.ts", self.seep)):
            rel = Path("extensions") / name
            for folder in (self.prompts, self.seep):
                (folder / rel).write_bytes(b"same")
            os.link(linked / rel, self.root / name)
        names = [p.name for p in snapshot(self.seep) if p.suffix in (".ts", ".md")]
        self.check_unowned(self.seep, excluded=names)

    def test_mcp_preserves_other_fields(self):
        config = self.default / "mcp.json"
        expected = {"mcpServers": {"personal": {"args": ["user"]}},
                    "options": {"enabled": False, "tags": ["local"]}, "version": 3}
        expected["mcpServers"]["seep"] = {"args": ["seep_mcp_server.py"]}
        config.write_text(json.dumps(expected), encoding="utf-8")
        self.check_unowned(self.default, excluded=("-> seep",))
        self.assertEqual(json.loads(config.read_bytes()), expected)

    def test_manual_config_keeps_original_bytes_in_custom_directory(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi))
        # Exact names and argument substrings also occur in handwritten entries.
        (self.seep / "mcp.json").write_bytes(
            b'\xef\xbb\xbf{ "mcpServers" : {\r\n'
            b'  "seep": {"args":["local/seep_mcp_server.py.old"]},\r\n'
            b'  "js-reverse": {"args":["note:js-reverse-mcp"]},\r\n'
            b'  "playwright": {"args":["@playwright/mcp"]},\r\n'
            b'  "personal": {"args":["seep_mcp_server.py"]}}, "other": true }\r\n')
        (self.seep / "settings.json").write_bytes(
            b'\xef\xbb\xbf{ "packages": ["npm:pi-open-tui",\r\n'
            b'    {"source":"npm:user","extensions":["local.ts"]}, "npm:pi-open-tui" ] }')
        self.check_unowned(self.seep, excluded=("npm:pi-open-tui", "-> seep", "js-reverse", "playwright"))
        self.check_legacy_restore(self.seep, {
            "mcp.json": b'\xef\xbb\xbf{ "other": false }\r\n',
            "settings.json": b'{ "packages": [] }\r\n',
        })

    def test_no_receipt_does_not_parse_or_rewrite_invalid_config(self):
        (self.default / "mcp.json").write_bytes(b'{"unfinished":')
        (self.default / "settings.json").write_bytes(b'\xff\x00')
        self.check_unowned(self.default)

    def test_relative_pi(self):
        self.env.update(PI_CODING_AGENT_DIR=self.pi.name)
        self.check_unowned(self.pi)
        self.check_legacy_restore(self.pi, {"lab-mode.flag": b"older\r\n"})

    def test_default(self):
        self.check_unowned(self.default)
        self.check_legacy_restore(self.default, {"lab-mode.flag": b"older\r\n"})

    def test_purge_preserves_unowned_backups_and_profile(self):
        self.env.update(SEEP_AGENT_DIR=str(self.seep))
        for agent in (self.default, self.pi, self.seep):
            history = agent / "backup-old"
            history.mkdir()
            (history / "marker").write_bytes(b"old")
        dsh = Path(self.env["DSH_HOME"])
        profile = dsh / "profiles/web"
        profile.mkdir(parents=True)
        (profile / "package.json").write_bytes(b'{"dsh":{"profile":{"bundles":["seep-lab"]}}}')
        (profile / "cordis.patch.yml").write_bytes(b"- id: seep-workbench-boot\r\n- id: local\r\n")
        (dsh / "seep-workbench.status.json").write_bytes(b"user data")
        setup = Path(self.command[-1]).parent
        (setup / "cordis.generated.yml").write_bytes(b"personal\r\n")
        before = snapshot(dsh), snapshot(setup)
        self.check_unowned(self.seep, "-Purge" if self.ps else "--purge", excluded=("backup-old",))
        self.assertEqual((snapshot(dsh), snapshot(setup)), before)

    def test_empty_selection(self):
        self.env.update(SEEP_AGENT_DIR=str(self.seep), PI_CODING_AGENT_DIR=str(self.pi))
        (self.seep / "lab-mode.flag").unlink()
        for name in ("AGENTS.md", "SYSTEM.md"):
            (self.seep / name).write_bytes(b"no matching source")
        before = self.agents()
        self.assertIn(self.seep.name, self.invoke(self.yes))
        self.assertEqual(self.agents(), before)

    def test_invalid_paths(self):
        self.env.update(SEEP_AGENT_DIR="   ", PI_CODING_AGENT_DIR=str(self.pi))
        before = self.agents()
        self.invoke(self.yes, invalid=True)
        self.env.update(SEEP_AGENT_DIR=str(self.seep))
        self.invoke(self.yes, self.restore, invalid=True)
        self.invoke(self.yes, self.restore, "", invalid=True)
        self.invoke(self.yes, self.restore, str(self.pi / "personal.bin"), invalid=True)
        self.assertEqual(self.agents(), before)

    def test_reject_root_in_validator_only(self):
        # Exercise just the path function. No inventory or uninstall code in this copy.
        script = Path(self.command[-1])
        source = script.read_text(encoding="utf-8-sig")
        if self.ps:
            start = source.index("function Resolve-SafeDirectory")
            validator = source[start:source.index("\n}", start) + 2]
            probe = "try { Resolve-SafeDirectory '/' } catch { exit 0 }\nexit 1"
            script.write_text(validator + "\n" + probe, encoding="utf-8-sig")
        else:
            start = source.index("safe_directory() {")
            validator = source[start:source.index("\n}", start) + 2]
            script.write_bytes((validator + "\n! safe_directory /\n").encode())
        self.invoke()


@unittest.skipUnless(BASH, "Bash unavailable")
class Bash(UninstallCases, unittest.TestCase):
    ps = None


@unittest.skipUnless(PWSH, "PowerShell 7 unavailable")
class PowerShell7(UninstallCases, unittest.TestCase):
    ps = PWSH


@unittest.skipUnless(WINDOWS_PS, "Windows PowerShell unavailable")
class WindowsPowerShell(UninstallCases, unittest.TestCase):
    ps = WINDOWS_PS


if __name__ == "__main__":
    unittest.main()
