"""Offline exit-code tests for a temporary installer with synthetic child scripts."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SETUP = Path(__file__).resolve().parent
STEPS = ("environment", "extract-deps", "install-python", "install-pi", "generate-configs",
         "install-capabilities", "install-ida", "verify")


class InstallExitCases:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=SETUP.parent, suffix=".tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.setup = self.root / "copy here/setup"
        self.setup.mkdir(parents=True)
        profile = self.root / "profile"
        profile.mkdir()
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")
                    if k in os.environ}
        self.env.update(HOME=str(profile), USERPROFILE=str(profile), PATH=str(self.root),
                        TMP=str(self.root), TEMP=str(self.root), APPDATA=str(profile),
                        LOCALAPPDATA=str(profile), DSH_HOME=str(profile / "dsh"),
                        PSModuleAnalysisCachePath=str(self.root / "cache"),
                        POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")

        main = (SETUP / "install.ps1").read_text(encoding="utf-8-sig")
        main = main.replace("function Test-Environment", """
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
function Test-Environment""")
        start = main.index("function Test-Environment")
        end = main.index("# ---------------------------------------------------------------- 主流程", start)
        self.main = main
        self.write("install", main[:start] + r'''
function Test-Environment {
    Write-Host 'STEP=environment'
    if ($env:STALE) { $global:LASTEXITCODE = 29 }
}
''' + main[end:])
        for step in STEPS:
            if step != "environment":
                self.write(step, f'''Write-Host "STEP={step}"
if ($env:FAIL_STEP -eq "{step}") {{ exit 17 }}
exit 0''')

    def write(self, name, body):
        (self.setup / f"{name}.ps1").write_text(body, encoding="utf-8-sig")

    def run_install(self, *args, **env):
        result = subprocess.run(
            [self.ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(self.setup / "install.ps1"), "-NonInteractive", *args],
            cwd=self.root, env={**self.env, **env}, timeout=25, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = result.stdout.decode("utf-8-sig", errors="replace")
        steps = tuple(line[5:] for line in output.splitlines() if line.startswith("STEP="))
        return result.returncode, steps, output

    def test_required_exit(self):
        for step in ("extract-deps", "install-python", "install-pi", "generate-configs", "verify"):
            with self.subTest(step=step):
                code, steps, output = self.run_install(FAIL_STEP=step)
                self.assertEqual(code, 17, output)
                self.assertEqual(steps, STEPS[:STEPS.index(step) + 1], output)
                self.assertIn("[FAIL]", output)
                self.assertIn(step + ".ps1", output)
                self.assertNotIn("开工指南", output)
                self.assertNotIn("最终校验通过", output)
                self.assertNotIn("已部署完成", output)

    def test_existing_directories_still_require_integrity_check(self):
        safe = self.setup.parent / "Tool/mcp/Tool/safe"
        for name in ("js-reverse-mcp", "playwright-mcp"):
            (safe / name / "node_modules").mkdir(parents=True)
        code, steps, output = self.run_install(FAIL_STEP="extract-deps")
        self.assertEqual(code, 17, output)
        self.assertEqual(steps, ("environment", "extract-deps"), output)
        self.assertIn("[FAIL]", output)
        self.assertNotIn("开工指南", output)

    def test_corrupt_archive_stops_actual_check_at_top_level(self):
        for script in ('extract-deps.ps1', 'dependency_integrity.py'):
            shutil.copyfile(SETUP / script, self.setup / script)
        safe = self.setup.parent / 'Tool/mcp/Tool/safe'
        package = safe / 'js-reverse-mcp'
        modules = package / 'node_modules'
        modules.mkdir(parents=True)
        (modules / 'mine').write_bytes(b'private')
        (package / 'node_modules.zip').write_bytes(b'not a ZIP')
        code, steps, output = self.run_install(SEEP_PYTHON=sys.executable)
        self.assertNotEqual(code, 0, output)
        self.assertEqual(steps, ('environment',), output)
        self.assertIn('extract-deps.ps1', output)
        self.assertIn('[FAIL]', output)
        self.assertNotIn('最终校验通过', output)
        self.assertEqual((modules / 'mine').read_bytes(), b'private')
        self.assertFalse(list(safe.glob('.deps-*')))

    def test_missing_required_script(self):
        (self.setup / "generate-configs.ps1").unlink()
        code, steps, output = self.run_install()
        self.assertNotEqual(code, 0, output)
        self.assertEqual(steps, STEPS[:4], output)
        self.assertIn("[FAIL]", output)
        self.assertIn("generate-configs.ps1", output)

    def stub_python_discovery(self):
        # Keep the environment decision, but stub command discovery and every executable.
        self.write("install", self.main.replace("function Test-Environment", r'''
function Get-Command($Name) {
    if ($Name -in 'git', 'node') { return $Name }
    if ($Name -eq 'python' -and $env:FALLBACK) { return [pscustomobject]@{Source=$env:FALLBACK} }
}
function node { $global:LASTEXITCODE = 17 }
function git { $global:LASTEXITCODE = 17 }
function Test-Environment'''))

    def test_failed_python_probe(self):
        self.stub_python_discovery()
        self.write("python", 'Write-Host "STEP=python-probe"; "Python 3.12"; exit 17')
        code, steps, output = self.run_install(SEEP_PYTHON=str(self.setup / "python.ps1"))
        self.assertNotEqual(code, 0, output)
        self.assertEqual(steps, ("python-probe",), output)
        self.assertIn("环境检测失败", output)
        self.assertIn("Node.js 版本检测失败", output)
        self.assertIn("Git 版本检测失败", output)

    def test_python_minimum_and_fallback_before_extraction(self):
        self.stub_python_discovery()
        self.write("old", 'Write-Host "STEP=old"; "Python 3.10.14"; exit 0')
        self.write("supported", 'Write-Host "STEP=supported"; "Python 3.11.0"; exit 0')
        self.write("extract-deps", r'''
if ($env:SEEP_PYTHON -cne $env:FALLBACK) { throw 'wrong interpreter' }
Write-Host 'STEP=extract-deps'
''')
        old = str(self.setup / "old.ps1")
        code, steps, output = self.run_install("-SkipPython", SEEP_PYTHON=old)
        self.assertNotEqual(code, 0, output)
        self.assertEqual(steps, ("old",), output)
        self.assertIn("3.11+", output)

        code, steps, output = self.run_install(SEEP_PYTHON=old, FALLBACK=str(self.setup / "supported.ps1"))
        self.assertEqual(code, 0, output)
        self.assertEqual(steps, ("old", "supported") + STEPS[1:], output)

    def test_only_verify(self):
        self.write("verify", r'''
param([switch]$Detailed)
if (-not $Detailed) { throw 'missing -Detailed' }
Write-Host 'STEP=verify'
exit 17
''')
        code, steps, output = self.run_install("-OnlyVerify")
        self.assertEqual(code, 17, output)
        self.assertEqual(steps, ("verify",), output)

    def test_stale_exit_and_optional_failures(self):
        for step in ("extract-deps", "install-python", "install-pi", "generate-configs", "verify"):
            self.write(step, f'Write-Host "STEP={step}"')
        self.write("install-capabilities", 'Write-Host "STEP=install-capabilities"\nexit 17')
        self.write("install-ida", 'Write-Host "STEP=install-ida"\nthrow "optional error"')
        code, steps, output = self.run_install(STALE="1")
        self.assertEqual(code, 0, output)
        self.assertEqual(steps, STEPS, output)
        self.assertIn("install-capabilities.ps1", output)
        self.assertIn("optional error", output)
        self.assertNotIn("全套组件已部署完成", output)

    def test_optional_dsh_failures(self):
        Path(self.env["DSH_HOME"]).mkdir()
        for name in ("dsh-merge.py", "verify-dsh.py"):
            (self.setup / name).touch()
        self.write("python", r'''
if ($args[0] -like '*verify-dsh.py') { throw 'score error' }
Write-Host 'STEP=dsh-merge'
exit 17
''')
        code, steps, output = self.run_install(SEEP_PYTHON=str(self.setup / "python.ps1"))
        self.assertEqual(code, 0, output)
        self.assertEqual(steps, STEPS[:5] + ("dsh-merge",) + STEPS[5:], output)
        self.assertIn("DSH 挂载返回码 17", output)
        self.assertIn("score error", output)

    def test_explicit_skips(self):
        flags = ("-SkipPython", "-SkipPi", "-SkipDsh", "-SkipCapabilities", "-SkipTools")
        code, steps, output = self.run_install(*flags)
        self.assertEqual(code, 0, output)
        self.assertEqual(steps, ("environment", "extract-deps", "generate-configs", "verify"), output)
        for flag in flags:
            self.assertIn(flag, output)
        self.assertNotIn("全套组件已部署完成", output)

    def test_skip_and_throw(self):
        self.write("generate-configs", r'''
param([string]$DshSkills)
Write-Host 'STEP=generate-configs'
if ($DshSkills -ne 'none') { throw 'missing -DshSkills' }
throw 'generation failed'
''')
        code, steps, output = self.run_install("-SkipPi", "-SkipPython", "-DshSkills", "none")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(steps, ("environment", "extract-deps", "generate-configs"), output)
        self.assertIn("generation failed", output)


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell unavailable")
class WindowsPowerShell(InstallExitCases, unittest.TestCase):
    ps = shutil.which("powershell")


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 unavailable")
class PowerShell7(InstallExitCases, unittest.TestCase):
    ps = shutil.which("pwsh")


if __name__ == "__main__":
    unittest.main()
