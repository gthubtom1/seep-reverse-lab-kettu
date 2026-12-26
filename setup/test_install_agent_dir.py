"""Offline installer probes. Only temporary script copies and synthetic agents are used."""

from collections import Counter
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SETUP = Path(__file__).resolve().parent
BASH = shutil.which("bash")
if os.name == "nt" and shutil.which("git"):
    git_bash = Path(shutil.which("git")).parent.parent / "bin/bash.exe"
    if git_bash.is_file():
        BASH = str(git_bash)


def section(source, start, stop):
    first = source.index(start)
    return source[first:source.index(stop, first)]


def powershell_copies(setup):
    def source(name):
        return (SETUP / name).read_text(encoding="utf-8-sig")

    def write(name, content):
        (setup / name).write_text(content, encoding="utf-8-sig")

    # Keep candidate discovery up to PATH lookup. Never execute an interpreter.
    main = source("install.ps1")
    write("install.ps1", main[:main.index("$pyOnPath =")] + r'''
    Check-Candidates $pyCands
    if ($pyCands.Count) { $env:SEEP_PYTHON = $pyCands[0] }
}
''' + main[main.index('# ---------------------------------------------------------------- 主流程'):])
    deps = source("install-python.ps1")
    write("install-python.ps1", deps[:deps.index("$onPath =")] + r'''
Check-Candidates $pyCands
exit 0
''' + deps[deps.rindex('} finally {'):])

    pi = source("install-pi.ps1")
    write("install-pi.ps1", pi[:pi.index("$onPath =")] + r'''
    Check-Candidates $cands
}
''' + section(pi, '$savedSeepDir =', '# 挂载核心') + r'''
Resolve-SeepPython
if ($env:FAIL_PI) { throw 'simulated Pi failure' }
''' + section(pi, '$srcSkills =', '$srcPrompt =') + pi[pi.index('if (-not $SkipPackages)'):])

    # Change location before all other steps, after the entry point chose its root.
    write("extract-deps.ps1", 'Check-Root\nSet-Location -LiteralPath $PSScriptRoot\nexit 0')
    for name in ("generate-configs", "install-capabilities", "install-ida", "verify"):
        write(name + ".ps1", f'Check-Root\nWrite-Host "STEP={name}"\nexit 0')
    write("driver.ps1", r'''
$ErrorActionPreference = 'Stop'
function Check-Root {
    if ($AgentDir -cne $env:EXPECTED -or $env:SEEP_AGENT_DIR -cne $env:EXPECTED -or
        $env:PI_CODING_AGENT_DIR -cne $env:EXPECTED) { throw "wrong root at $PSCommandPath" }
}
function Check-Candidates($candidates) {
    Check-Root
    $marker = Join-Path $env:EXPECTED 'seep-venv/Scripts/python.exe'
    if ($env:NO_VENV) {
        if ($candidates.Count) { throw 'unexpected fallback venv' }
    } elseif (($candidates | Select-Object -Unique) -cne $marker) { throw 'wrong venv' }
    Write-Host 'STEP=venv'
}
function pi {
    Check-Root
    Write-Host 'STEP=pi'
    $global:LASTEXITCODE = 0
}
$seep = $env:SEEP_AGENT_DIR
$piRoot = $env:PI_CODING_AGENT_DIR
foreach ($script in 'install-python.ps1', 'install-pi.ps1', 'install.ps1') {
    Set-Location -LiteralPath $env:CALLER
    & (Join-Path $PSScriptRoot $script)
    if ($LASTEXITCODE -ne 0) { throw "failed $script" }
    if ($seep -cne $env:SEEP_AGENT_DIR -or $piRoot -cne $env:PI_CODING_AGENT_DIR -or
        $null -ne $env:SEEP_PYTHON -or $null -ne $env:PIP_BREAK_SYSTEM_PACKAGES) { throw "leak at $script" }
}
Set-Location -LiteralPath $env:CALLER
& "$PSScriptRoot/install.ps1" -OnlyVerify
if ($LASTEXITCODE -ne 0 -or $seep -cne $env:SEEP_AGENT_DIR -or $piRoot -cne $env:PI_CODING_AGENT_DIR) { exit 91 }
$env:FAIL_PI = '1'
& "$PSScriptRoot/install.ps1"
if ($LASTEXITCODE -ne 1 -or $seep -cne $env:SEEP_AGENT_DIR -or $piRoot -cne $env:PI_CODING_AGENT_DIR -or
    $null -ne $env:SEEP_PYTHON) { exit 92 }
exit 0
''')


def bash_copy(setup):
    source = (SETUP / "install.sh").read_text(encoding="utf-8-sig")
    probe = '\n'.join([
        'set -eu', 'cd "$CALLER"',
        section(source, 'AGENT_DIR=', 'GREEN='),
        'cd ..', 'PY_BIN=""',
        section(source, 'for v in "$AGENT_DIR/', 'if [ -z "$PY_BIN" ]'),
        '[[ "$AGENT_DIR" -ef "$EXPECTED" ]]',
        'if [[ -n "${NO_VENV:-}" ]]; then [[ -z "$PY_BIN" ]]; exit; fi',
        '[[ "$PY_BIN" -ef "$EXPECTED/seep-venv/bin/python" ]]',
        'ROOT="$PWD"', 'merge_py=stub',
        section(source, 'MERGE_JSON=', 'MERGE_RC='),
        '[[ "$MERGE_JSON" == ok ]]',
    ])
    (setup / 'probe.sh').write_bytes(probe.encode())


FAKE_PYTHON = r'''#!/bin/bash
set -eu
[[ "$SEEP_AGENT_DIR" -ef "$EXPECTED" && "$PI_CODING_AGENT_DIR" == "$SEEP_AGENT_DIR" ]]
[[ "$6" == --target && "$7" == "$SEEP_AGENT_DIR/mcp.json" ]]
echo ok
'''


class InstallCases:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=SETUP.parent, suffix=".tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        setup = self.root / "copy here/setup"
        setup.mkdir(parents=True)
        self.caller = self.root / "caller dir"
        profile = self.root / "profile"
        home = self.root / "home"
        profile.mkdir()
        home.mkdir()
        self.default = (profile if self.ps else home) / ".pi/agent"
        self.seep = self.caller / "Agent [B]"
        self.pi = self.caller / "Agent B"
        self.agents = (self.default, self.seep, self.pi)
        self.venv = "seep-venv/Scripts/python.exe" if self.ps else "seep-venv/bin/python"
        for agent in self.agents:
            marker = agent / self.venv
            marker.parent.mkdir(parents=True)
            marker.write_bytes(b"fixture" if self.ps else FAKE_PYTHON.encode())
            marker.chmod(0o755)
            sample = agent / "skills/demo/old"
            sample.parent.mkdir(parents=True)
            sample.write_bytes(b"unchanged")

        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")
                    if k in os.environ}
        self.env.update(HOME=str(home), USERPROFILE=str(profile), CALLER=str(self.caller),
                        TMP=str(self.root), TEMP=str(self.root), PATH=str(self.root),
                        APPDATA=str(profile), LOCALAPPDATA=str(profile), DSH_HOME=str(self.root / "dsh"),
                        PSModuleAnalysisCachePath=str(self.root / "cache"),
                        POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
        if self.ps:
            demo = setup.parent / "Tool/skill/demo"
            demo.mkdir(parents=True)
            (demo / "new").write_bytes(b"fixture")
            powershell_copies(setup)
            self.command = [self.ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(setup / "driver.ps1")]
        else:
            bash_copy(setup)
            self.command = [BASH, "--noprofile", "--norc", (setup / "probe.sh").as_posix()]

    def check(self, expected, **options):
        result = subprocess.run(self.command, cwd=self.root, timeout=25,
                                env=dict(self.env, EXPECTED=str(expected), **options),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = result.stdout.decode('utf-8-sig', errors='replace')
        self.assertEqual(result.returncode, 0, output)
        if self.ps:
            steps = Counter(line[5:] for line in output.splitlines() if line.startswith('STEP='))
            # Two standalone probes, then three venv checks each on success and failure.
            self.assertEqual(steps, {"venv": 8, "pi": 2, "verify": 2, "generate-configs": 1,
                                     "install-capabilities": 1, "install-ida": 1}, output)
        for agent in self.agents:
            demo = agent / "skills/demo"
            if self.ps and agent == expected:
                self.assertEqual((demo / "new").read_bytes(), b"fixture")
                self.assertFalse((demo / "old").exists())
            else:
                self.assertEqual((demo / "old").read_bytes(), b"unchanged")
                self.assertFalse((demo / "new").exists())

    def test_default(self):
        self.check(self.default)

    def test_pi_relative(self):
        self.check(self.pi, PI_CODING_AGENT_DIR=self.pi.name)

    def test_seep_relative_over_pi(self):
        self.check(self.seep, SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi))

    def test_seep_absolute(self):
        self.check(self.seep, SEEP_AGENT_DIR=str(self.seep))

    def test_empty_seep_uses_pi(self):
        self.check(self.pi, SEEP_AGENT_DIR="", PI_CODING_AGENT_DIR=self.pi.as_posix())

    def test_missing_venv_does_not_use_other_root(self):
        (self.seep / self.venv).unlink()
        self.check(self.seep, SEEP_AGENT_DIR=self.seep.name, PI_CODING_AGENT_DIR=str(self.pi), NO_VENV="1")


@unittest.skipUnless(BASH, "Bash unavailable")
class Bash(InstallCases, unittest.TestCase):
    ps = None


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell unavailable")
class WindowsPowerShell(InstallCases, unittest.TestCase):
    ps = shutil.which("powershell")


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 unavailable")
class PowerShell7(InstallCases, unittest.TestCase):
    ps = shutil.which("pwsh")


if __name__ == "__main__":
    unittest.main()
