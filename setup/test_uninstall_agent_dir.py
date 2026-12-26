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

    def invoke(self, *args, invalid=False):
        result = subprocess.run([*self.command, *args], cwd=self.caller, env=self.env,
                                timeout=30, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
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
