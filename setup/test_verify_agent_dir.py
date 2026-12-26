"""Exercise only the directory and local file checks of the verifiers, offline."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SETUP = Path(__file__).resolve().parent
BASH = shutil.which("bash")
WINDOWS_PS = shutil.which("powershell")
PWSH = shutil.which("pwsh")


def section(source, start, stop):
    first = source.index(start)
    return source[first:source.index(stop, first)]


def bash_probe():
    source = (SETUP / "verify.sh").read_text(encoding="utf-8-sig")
    return "\n".join([
        r'''
PATH=""
HOME="$PWD/home"
cd caller || exit 10
before_seep=${SEEP_AGENT_DIR-unset}
before_pi=${PI_CODING_AGENT_DIR-unset}
''',
        section(source, 'AGENT_DIR=', 'MANUAL_DIR='),
        section(source, 'check_optn() {', '\n\necho -e'),
        r'''
printf 'ROOT=%s\n' "$AGENT_DIR"
cd .. || exit 11
PY_BIN=""
''',
        section(source, 'for v in "$AGENT_DIR/', '\n\n'),
        'if [[ -n "$PY_BIN" ]]; then printf "MARK=%s\\n" "$(<"$PY_BIN")"; fi',
        section(source, 'if [ -d "$AGENT_DIR" ]; then', '\n\n'),
        r'''
[[ $before_seep == "${SEEP_AGENT_DIR-unset}" && $before_pi == "${PI_CODING_AGENT_DIR-unset}" ]]
''',
    ])


def powershell_probe():
    source = (SETUP / "verify.ps1").read_text(encoding="utf-8-sig")
    return "\n".join([
        r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Set-Location -LiteralPath ./caller
$beforeSeep = $env:SEEP_AGENT_DIR
$beforePi = $env:PI_CODING_AGENT_DIR
''',
        section(source, '$AgentDir ', '$ManualDir '),
        r'''
"ROOT=$AgentDir"
Set-Location -LiteralPath ..
''',
        # Stop before interpreter discovery. Read the candidate as data, never run it.
        section(source, '$cands = @()', '$onPath = Get-Command'),
        r'''
foreach ($candidate in $cands) { "MARK=$(Get-Content -LiteralPath $candidate)" }
function Test-ManualItem($category, $name, $predicate, $hint, $expected, $target) {
    if (& $predicate) { "PASS $name" } else { "OPTN $name" }
    "TARGET=$target"
}
function Test-CheckItem($category, $name, $predicate, $hint, $expected, $target) {
    "PYTHON=$target"
}
''',
        section(source, '# 如果检测到用户本地的 Pi Agent', '\n\n'),
        section(source, 'Test-CheckItem "MCP" "Python 解释器', '\n\n'),
        r'''
if ($beforeSeep -cne $env:SEEP_AGENT_DIR -or $beforePi -cne $env:PI_CODING_AGENT_DIR) { exit 12 }
''',
    ])


class VerifyCases:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=SETUP.parent, suffix=".tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        profile = self.root / "profile" if self.ps else self.root / "home"
        self.default = profile / ".pi/agent"
        self.seep = self.root / "caller/测试 [B] dir"
        self.pi = self.root / "caller/测试 [C] dir"
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")
                    if k in os.environ}
        self.env.update(PATH=str(self.root), HOME=str(self.root / "home"),
                        USERPROFILE=str(profile), TMP=str(self.root), TEMP=str(self.root),
                        APPDATA=str(self.root), LOCALAPPDATA=str(self.root),
                        PSModuleAnalysisCachePath=str(self.root / "cache"),
                        POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
        (self.root / "home").mkdir(exist_ok=True)
        for folder in (self.default, self.seep, self.pi):
            marker = folder / "seep-venv/Scripts/python.exe"
            marker.parent.mkdir(parents=True)
            marker.write_text(folder.name, encoding="utf-8-sig" if self.ps else "utf-8")
            marker.chmod(0o755)

    def check_root(self, expected, *, seep=None, pi=None, missing=False):
        if seep is not None:
            self.env["SEEP_AGENT_DIR"] = seep
        if pi is not None:
            self.env["PI_CODING_AGENT_DIR"] = pi
        skill = (self.default if missing else expected) / "skills/softseep/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.touch()
        if self.ps:
            (self.root / "probe.ps1").write_text(powershell_probe(), encoding="utf-8-sig")
            args = [self.ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", "./probe.ps1"]
        else:
            (self.root / "probe.sh").write_bytes(bash_probe().encode("utf-8"))
            args = [BASH, "--noprofile", "--norc", "probe.sh"]
        result = subprocess.run(args, cwd=self.root, env=self.env, timeout=20,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        output = result.stdout.decode("utf-8-sig").replace("\r\n", "\n")
        self.assertEqual(result.returncode, 0, output)
        marks = [line for line in output.splitlines() if line.startswith("MARK=")]
        self.assertEqual(marks, [f"MARK={expected.name}"], output)
        root = output.splitlines()[0].removeprefix("ROOT=")
        self.assertIn("OPTN" if missing else "PASS", output)
        if self.ps:
            self.assertEqual(Path(root), expected)
            self.assertIn(f"({expected / 'skills/softseep'})", output)
            self.assertIn(f"TARGET={expected / 'skills/softseep'}", output)
            self.assertIn(f"PYTHON=SEEP_PYTHON / {expected / 'seep-venv'}", output)
        else:
            self.assertIn(f"({root}/skills/softseep)", output)

    def test_both_prefer_seep(self):
        self.check_root(self.seep, seep=self.seep.as_posix(), pi=self.pi.as_posix())

    def test_seep_only(self):
        self.check_root(self.seep, seep=str(self.seep))

    def test_pi_only(self):
        self.check_root(self.pi, pi=str(self.pi))

    def test_default(self):
        self.check_root(self.default)

    def test_relative_seep(self):
        self.check_root(self.seep, seep=self.seep.name)

    def test_relative_pi_missing_skill(self):
        self.check_root(self.pi, pi=self.pi.name, missing=True)


@unittest.skipUnless(BASH, "Bash unavailable")
class Bash(VerifyCases, unittest.TestCase):
    ps = None


@unittest.skipUnless(WINDOWS_PS, "Windows PowerShell unavailable")
class WindowsPowerShell(VerifyCases, unittest.TestCase):
    ps = WINDOWS_PS


@unittest.skipUnless(PWSH, "PowerShell 7 unavailable")
class PowerShell(VerifyCases, unittest.TestCase):
    ps = PWSH


if __name__ == "__main__":
    unittest.main()
