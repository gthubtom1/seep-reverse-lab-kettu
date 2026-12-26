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

    def test_legacy_keeps_same_name_skill_and_unlisted_children(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name)
        source = self.prompts.parent / "skill/demo"
        installed = self.seep / "skills/demo"
        for folder in (source, installed):
            folder.mkdir(parents=True)
            (folder / "example.txt").write_bytes(b"same")
        (installed / "personal.txt").write_bytes(b"local")
        before = snapshot(installed)
        self.assertNotIn("demo", self.invoke(self.dry))
        self.invoke(self.yes)
        self.assertEqual(snapshot(installed), before)
        backup, = self.seep.glob("backup-uninstall-*")
        self.assertEqual(set(snapshot(backup)), {Path("lab-mode.flag")})

    def round_trip(self, selected):
        before = self.agents()
        preview = self.invoke(self.dry)
        self.assertIn("lab-mode.flag", preview)
        self.assertIn(selected.name, preview)
        self.assertEqual(self.agents(), before)

        output = self.invoke(self.yes)
        backups = list(selected.glob("backup-uninstall-*"))
        self.assertEqual(len(backups), 1, output)
        backup = backups[0]
        expected = {p: data for p, data in before[selected].items() if p.name != "personal.bin"}
        self.assertEqual(snapshot(backup), expected, output)
        removed = self.agents()
        for agent, files in before.items():
            if agent != selected:
                self.assertEqual(removed[agent], files)
        for path, data in expected.items():
            if data is not None:
                self.assertFalse((selected / path).exists(), output)
        self.assertEqual((selected / "personal.bin").read_bytes(), b"\x00\xff\n")

        relative = Path(os.path.relpath(backup, self.caller)).as_posix() + "/"
        preview = self.invoke(self.dry, self.restore, relative)
        self.assertIn("lab-mode.flag", preview)
        self.assertEqual(self.agents(), removed)
        output = self.invoke(self.restore, relative)
        backup_dir = Path(backup.name)
        before[selected][backup_dir] = None
        before[selected].update({backup_dir / p: data for p, data in expected.items()})
        self.assertEqual(self.agents(), before, output)

    def test_both_prefer_relative_seep(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi))
        (self.seep / "extensions").mkdir()
        for name in ("extensions/marker (test) [1].ts", "AGENTS.md", "SYSTEM.md"):
            for folder in (self.prompts, self.seep):
                (folder / name).write_bytes(name.encode() + b"\x00\r\n")
        self.round_trip(self.seep)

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
        before = snapshot(self.seep)
        preview = self.invoke(self.dry)
        for path in before:
            if path.suffix in (".ts", ".md"):
                self.assertNotIn(path.name, preview)
        self.invoke(self.yes)
        flag = before.pop(Path("lab-mode.flag"))
        backup, = self.seep.glob("backup-uninstall-*")
        self.assertEqual(snapshot(backup), {Path("lab-mode.flag"): flag})
        for path, data in before.items():
            if data is not None:
                self.assertEqual((self.seep / path).read_bytes(), data)

    def test_mcp_preserves_other_fields(self):
        config = self.default / "mcp.json"
        expected = {"mcpServers": {"personal": {"args": ["user"]}},
                    "options": {"enabled": False, "tags": ["local"]}, "version": 3}
        expected["mcpServers"]["seep"] = {"args": ["seep_mcp_server.py"]}
        config.write_text(json.dumps(expected), encoding="utf-8")
        self.invoke(self.yes)
        del expected["mcpServers"]["seep"]
        self.assertEqual(json.loads(config.read_bytes()), expected)

    def test_config_round_trip_in_custom_directory(self):
        self.env.update(SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi))
        mcp = self.seep / "mcp.json"
        settings = self.seep / "settings.json"
        services = {"personal": {"command": "fixture"}}
        package = {"source": "npm:user", "extensions": ["local.ts"]}
        mcp.write_text(json.dumps({"mcpServers": {**services, "seep": {"args": ["seep_mcp_server.py"]}}}),
                       encoding="utf-8")
        settings.write_text(json.dumps({"packages": ["npm:pi-open-tui", package]}), encoding="utf-8")
        before = self.agents()
        preview = self.invoke(self.dry)
        self.assertIn("npm:pi-open-tui", preview)
        self.assertIn("-> seep", preview)
        self.assertEqual(self.agents(), before)
        self.invoke(self.yes)
        self.assertEqual(json.loads(mcp.read_bytes()), {"mcpServers": services})
        self.assertEqual(json.loads(settings.read_bytes()), {"packages": [package]})
        backup, = self.seep.glob("backup-uninstall-*")
        self.invoke(self.restore, str(backup))
        for name in ("mcp.json", "settings.json"):
            self.assertEqual((self.seep / name).read_bytes(), before[self.seep][Path(name)])
        for other in (self.default, self.pi):
            self.assertEqual(snapshot(other), before[other])

    def test_relative_pi(self):
        self.env.update(PI_CODING_AGENT_DIR=self.pi.name)
        self.round_trip(self.pi)

    def test_default(self):
        self.round_trip(self.default)

    def test_purge_only_children_of_absolute_seep(self):
        self.env.update(SEEP_AGENT_DIR=str(self.seep))
        for agent in (self.default, self.pi, self.seep):
            history = agent / "backup-old"
            history.mkdir()
            (history / "marker").write_bytes(b"old")
        before = self.agents()
        output = self.invoke(self.yes, "-Purge" if self.ps else "--purge")
        self.assertEqual(snapshot(self.default), before[self.default])
        self.assertEqual(snapshot(self.pi), before[self.pi])
        self.assertFalse((self.seep / "backup-old").exists())
        self.assertEqual((self.seep / "personal.bin").read_bytes(), b"\x00\xff\n")
        backups = list(self.seep.glob("backup-uninstall-*/lab-mode.flag"))
        self.assertEqual(len(backups), 1, output)
        self.assertEqual(backups[0].read_bytes(), before[self.seep][Path("lab-mode.flag")])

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
