"""Offline Windows CLI checks using an isolated installer copy and fake commands."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = Path("setup/kettu-bot/install-kettu-bot.ps1")

# Only run the file protection helpers in the isolated copy. Stub dependency checks.
PYTHON = r"""@echo off
if /i "%~nx3"=="mcp-merge.py" goto protect
if /i "%~nx3"=="install_receipt.py" goto protect
if /i "%~nx3"=="dependency_integrity.py" goto protect
goto probe
:protect
    "%GUARD_PYTHON%" %*
    if errorlevel 1 exit /b 1
    exit /b 0
:probe
>>calls echo [%~nx0]
if "%~1"=="--version" (
    >>calls echo --version
    echo %VERSION_TEXT%
    exit /b %VERSION_RC%
)
if "%~1"=="-c" (
    >>calls echo %~1
    >>calls echo %~2
    if not "%~2"=="import mcp" exit /b 99
    if exist ready exit /b 0
    exit /b 1
)
if "%~3"=="-c" (
    >>calls echo %~1
    >>calls echo %~2
    >>calls echo %~3
    >>calls echo %~4
    exit /b %RUNTIME_RC%
)
:log
if "%~1"=="" exit /b 0
>>calls echo %~1
shift
goto log
"""

DEPS = r"""
[IO.File]::WriteAllLines("$PWD\deps", @($env:SEEP_PYTHON, $env:SEEP_AGENT_DIR) + $args)
Write-Output 'dependency output'
if ($env:REPAIR -eq 'yes') { New-Item ready -ItemType File | Out-Null }
exit ([int]$env:DEPS_RC)
"""

RUNNER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
# Hide hard-coded host Python locations even when all simulated candidates fail.
function Test-Path {
    param([string]$LiteralPath, [string]$PathType = 'Any')
    if (-not $LiteralPath.StartsWith("$PWD\", [StringComparison]::OrdinalIgnoreCase)) { return $false }
    Microsoft.PowerShell.Management\Test-Path @PSBoundParameters
}
$options = @{
    AgentDir = "$PWD\out\agent"
    SharedSkillsDir = "$PWD\out\shared skills"
    StateRoot = "$PWD\out\data"
    SkipIda = $true
}
if ($env:EXPLICIT) { $options.Python = $env:EXPLICIT }
if ($env:USE_ROOT_ENV) { $options.Remove('AgentDir') }
if ($env:OVERLAP) { $options.SharedSkillsDir = "$PWD\out\agent\nested" }
if ($env:FAKE_IDA) {
    $options.SkipIda = $false
    $options.IdaRoot = "$PWD\fixture"
}
foreach ($flag in $args) { $options[$flag] = $true }
try { & .\setup\kettu-bot\install-kettu-bot.ps1 @options }
catch { Write-Host $_.Exception.Message; exit 1 }
"""


STUB_PACKAGE = b'{"name":"stub","version":"1.0.0"}'


class Preflight:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT, prefix="py check ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.agent = self.root / "out/agent"
        self.state = self.root / "out/data/state"
        self.selected = self.root / "my python.cmd"
        self.fallback = self.root / "bin/python.cmd"
        for name in ("setup/kettu-bot/pi-extensions/cmd-guard/index.ts",
                     "Tool/prompts/SYSTEM.md",
                     "Tool/prompts/AGENTS.md", "Tool/prompts/extensions/stub.ts",
                     "Tool/skill/stub/demo.txt", "Tool/scripts/tool_inventory.py", "Tool/mcp/seep_mcp_server.py",
                     "Tool/mcp/Tool/safe/js-reverse-mcp/build/src/index.js", "bin/node.exe"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        safe = self.root / "Tool/mcp/Tool/safe"
        for module in ("js-reverse-mcp", "playwright-mcp"):
            folder = safe / module
            folder.mkdir(parents=True, exist_ok=True)
            with ZipFile(folder / "node_modules.zip", "w") as archive:
                archive.writestr("node_modules/stub/package.json", STUB_PACKAGE)
                archive.writestr("node_modules/stub/file.txt", "fixture")
        js = safe / "js-reverse-mcp"
        (js / "node_modules/stub").mkdir(parents=True)
        (js / "node_modules/stub/package.json").write_bytes(STUB_PACKAGE)
        (js / "build/src/index.js").write_bytes(b"fixture")
        (safe / "ida-pro-mcp").mkdir()
        with ZipFile(safe / "ida-pro-mcp/venv.zip", "w") as archive:
            archive.writestr(".venv/pyvenv.cfg", "fixture")
            archive.writestr(".venv/Scripts/python.exe", "fixture")
        for helper in ("dependency_integrity.py", "extract-deps.ps1"):
            shutil.copyfile(ROOT / "setup" / helper, self.root / "setup" / helper)
        shutil.copyfile(ROOT / INSTALLER, self.root / INSTALLER)
        shutil.copyfile(ROOT / "setup/mcp-merge.py", self.root / "setup/mcp-merge.py")
        shutil.copyfile(ROOT / "setup/install_receipt.py", self.root / "setup/install_receipt.py")
        self.selected.write_text(PYTHON, encoding="ascii")
        fallback = PYTHON.replace("%VERSION_TEXT%", "Python 3.12.1").replace("%VERSION_RC%", "0")
        self.fallback.write_text(fallback, encoding="ascii")
        (self.root / "setup/install-python.ps1").write_text(DEPS, encoding="utf-8-sig")
        (self.root / "run.ps1").write_text(RUNNER, encoding="utf-8-sig")
        scratch = self.root / "tmp"
        scratch.mkdir()
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")}
        self.env.update(GUARD_PYTHON=sys.executable, PATH=str(self.root / "bin"), USERPROFILE=str(scratch), HOME=str(scratch),
                        TEMP=str(scratch), TMP=str(scratch), APPDATA=str(scratch), LOCALAPPDATA=str(scratch),
                        PSModuleAnalysisCachePath=str(scratch / "cache"), POWERSHELL_UPDATECHECK="Off",
                        POWERSHELL_TELEMETRY_OPTOUT="1", EXPLICIT=str(self.selected),
                        SEEP_PYTHON=str(self.fallback), VERSION_TEXT="Python 3.11.0", VERSION_RC="0",
                        RUNTIME_RC="0", DEPS_RC="0", REPAIR="yes")

    @staticmethod
    def without_requirements(tokens):
        # 缺件清单那一步是安装末尾的旁路检查，不属于预检序列；按调用分组剔除。
        groups, current = [], []
        for token in tokens:
            if token.startswith("[") and token.endswith("]") and current:
                groups.append(current)
                current = []
            current.append(token)
        if current:
            groups.append(current)
        return [token for group in groups if "check-requirements.py" not in group for token in group]

    def run_cli(self, *flags, error=None, existing=False, **env):
        result = subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", "run.ps1", *flags], cwd=self.root, env={**self.env, **env},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=20)
        output = result.stdout.decode("utf-8-sig", errors="replace")
        log = self.root / "calls"
        raw_calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        self.calls = self.without_requirements(raw_calls)
        if error:
            self.assertNotEqual(result.returncode, 0, self.calls)
            self.assertIn(error, output)
            if not existing:
                self.assertFalse((self.root / "out").exists(), "preflight created installation paths")
        else:
            self.assertEqual(result.returncode, 0, output[-550:])
        return output

    def test_too_old(self):
        (self.root / "ready").touch()
        self.run_cli("SkipDeps", "SkipSkills", error="3.11+", VERSION_TEXT="Python 3.10.14")
        self.assertEqual(self.calls, ["[my python.cmd]", "--version"])

    def test_missing_explicit(self):
        self.selected.unlink()
        self.run_cli(error=str(self.selected))
        self.assertEqual(self.calls, [])

    def test_broken_exit(self):
        self.run_cli(error="3.11+", VERSION_RC="9")
        self.assertEqual(self.calls, ["[my python.cmd]", "--version"])

    def test_malformed_version(self):
        self.run_cli(error="3.11+", VERSION_TEXT="Python 3.11broken")

    def test_version_works_but_runtime_broken(self):
        self.run_cli("SkipDeps", error="3.11+", RUNTIME_RC="8")
        self.assertNotIn("import mcp", self.calls)

    def test_auto_skips_invalid(self):
        (self.root / "ready").touch()
        self.run_cli("SkipSkills", EXPLICIT="", SEEP_PYTHON=str(self.selected), VERSION_TEXT="Python 3.9.9")
        self.assertEqual(self.calls[:4], ["[my python.cmd]", "--version", "[python.cmd]", "--version"])
        self.assertEqual(self.summary()["python"], str(self.fallback))

    def test_auto_exhausted(self):
        self.fallback.unlink()
        self.run_cli(error="3.11+", EXPLICIT="", SEEP_PYTHON=str(self.selected), VERSION_RC="1")

    def summary(self):
        return json.loads((self.state / "install-summary.json").read_text(encoding="utf-8-sig"))

    def check_deps(self):
        self.assertEqual((self.root / "deps").read_text(encoding="utf-8-sig").splitlines(),
                         [str(self.selected), str(self.agent)])

    def test_dependency_failure_even_if_repaired(self):
        self.run_cli("SkipSkills", error="install-python.ps1 返回码 17", DEPS_RC="17")
        self.check_deps()
        self.assertEqual(self.calls.count("import mcp"), 1)

    def test_dependency_recheck_fails(self):
        self.run_cli(error="仍不能 import mcp", REPAIR="no")
        self.check_deps()
        self.assertEqual(self.calls.count("import mcp"), 2)

    def test_ready_at_boundary(self):
        (self.root / "ready").touch()
        self.run_cli("SkipDeps", "SkipSkills", "SkipInventory")
        self.assertFalse((self.root / "deps").exists())
        self.assertIsNone(self.summary()["tool_inventory"])
        self.assertIn("seep", self.summary()["mcp_services"])
        self.assertFalse(self.summary()["degraded"])

    def test_no_services(self):
        (self.root / "bin/node.exe").unlink()
        output = self.run_cli("SkipDeps", "SkipSkills")
        self.assertEqual(self.summary()["mcp_services"], [])
        self.assertIsNone(self.summary()["pi_mcp"])
        self.assertFalse((self.agent / "mcp.json").exists())
        self.assertIn("跳过 MCP 登记", output)
        notes = next(self.state.glob("*.md")).read_text(encoding="utf-8-sig")
        self.assertIn("跳过 MCP 登记", notes)
        self.assertNotIn("add_mcp_server", notes)

    def test_skip_deps_prevents_optional_pip(self):
        (self.root / "fixture").mkdir()
        (self.root / "fixture/ida.exe").touch()
        helper = 'param([string]$IdaRoot, [switch]$SkipPip)\n[IO.File]::WriteAllText("$PWD\\skip", [string]$SkipPip)'
        (self.root / "setup/install-ida.ps1").write_text(helper, encoding="utf-8-sig")
        self.run_cli("SkipDeps", "SkipSkills", FAKE_IDA="1")
        self.assertEqual((self.root / "skip").read_text(), "True")

    def test_invalid_or_conflicting_config_stops_before_copy(self):
        self.agent.mkdir(parents=True)
        (self.root / "ready").touch()
        path = self.agent / "mcp.json"
        for raw in (b'{', b'{"mcpServers":null}', b'{"x":1,"x":2}', b'\xff\xfe{}',
                    b'{"mcpServers":{"seep":{"command":"private-value"}}}'):
            with self.subTest(raw=raw):
                path.write_bytes(raw)
                output = self.run_cli("SkipDeps", "SkipSkills", error="配置保护", existing=True)
                self.assertNotIn("private-value", output)
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(list(self.agent.iterdir()), [path])
                self.assertFalse(self.state.exists())

    def test_user_fields_and_retry(self):
        self.agent.mkdir(parents=True)
        (self.root / "ready").touch()
        path = self.agent / "mcp.json"
        server = {"command": str(self.selected), "args": [str(self.root / "Tool/mcp/seep_mcp_server.py")],
                  "env": {"CUSTOM": "private-value"}, "disabled": True, "timeout": 36}
        data = {"mcpServers": {"seep": server, "elsewhere": {"url": "local-fixture"}}, "title": "已有配置"}
        for _ in range(18):
            data["extra"] = {"nested": data.get("extra", 1)}
        original = json.dumps(data, ensure_ascii=False).encode("utf-8-sig")
        path.write_bytes(original)
        output = self.run_cli("SkipDeps", "SkipSkills")
        self.assertNotIn("private-value", output)
        self.assertEqual(next(self.agent.glob("backup-kettu-bot-*/mcp.json")).read_bytes(), original)
        actual = json.loads(path.read_bytes())
        self.assertIn("seep-js-reverse", actual["mcpServers"])
        del actual["mcpServers"]["seep-js-reverse"]
        self.assertEqual(actual, data)
        before = path.read_bytes(), path.stat().st_mtime_ns
        self.run_cli("SkipDeps", "SkipSkills")
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_agent_directory_precedence(self):
        for use_env, seep, expected in [("1", "", "from Pi"), ("1", "from Seep", "from Seep"),
                                        ("", "from Seep", "out/agent")]:
            with self.subTest(expected=expected):
                self.run_cli("SkipDeps", "SkipSkills", USE_ROOT_ENV=use_env,
                             SEEP_AGENT_DIR=seep, PI_CODING_AGENT_DIR="from Pi")
                root = self.root / expected
                self.assertEqual(Path(self.summary()["agent_dir"]), root)
                self.assertEqual(Path(self.summary()["agent_receipt"]), root / ".seep-install-receipt.json")
                self.assertTrue((root / ".seep-install-receipt.json").is_file())

    def test_shared_conflict_before_pi_or_state_and_retry(self):
        private = self.root / "out/shared skills/stub/personal"
        private.parent.mkdir(parents=True)
        private.write_bytes(b"private")
        self.run_cli("SkipDeps", existing=True, error="安装文件校验")
        self.assertFalse(self.agent.exists())
        self.assertFalse(self.state.exists())
        private.parent.rename(private.parent.with_name("untouched"))
        self.run_cli("SkipDeps")
        self.assertEqual((private.parent.parent / "untouched/personal").read_bytes(), b"private")
        self.assertEqual(json.loads((self.state / "shared-skills-manifest.json").read_bytes())["receipt"],
                         self.summary()["shared_receipt"])

    def test_overlapping_roots_fail_before_copy(self):
        self.run_cli("SkipDeps", OVERLAP="1", error="安装文件校验")
        self.assertFalse(list((self.root / "tmp").glob("pi-files-*")))

    def test_personal_inventory_and_system_survive(self):
        self.agent.mkdir(parents=True)
        for name in ("SYSTEM.md", "tools.json"):
            (self.agent / name).write_bytes(b"personal")
        (self.root / "Tool/scripts/tool_inventory.py").unlink()
        self.run_cli("SkipDeps")
        self.assertIsNone(self.summary()["tool_inventory"])
        owned = json.loads(Path(self.summary()["agent_receipt"]).read_bytes())["entries"]
        for name in ("SYSTEM.md", "tools.json"):
            self.assertNotIn(name, owned)
            self.assertEqual((self.agent / name).read_bytes(), b"personal")

    def test_auto_prefers_valid_env_without_mcp(self):
        self.run_cli("SkipDeps", "SkipSkills", EXPLICIT="", SEEP_PYTHON=str(self.selected))
        self.assertEqual(self.summary()["python"], str(self.selected))
        self.assertNotIn("[python.cmd]", self.calls)

    def check_missing(self, skip_deps, skip_skills):
        flags = []
        if skip_deps:
            flags.append("SkipDeps")
        if skip_skills:
            flags.append("SkipSkills")
        output = self.run_cli(*flags)
        agents = (self.agent / "AGENTS.md").read_text(encoding="utf-8-sig")
        binding = json.loads(next(line for line in agents.splitlines() if line.startswith("{")))
        self.assertEqual(binding, {"python": str(self.selected), "data_root": str(self.agent),
                                   "script": str(self.agent / "seep-inventory/tool_inventory.py")})
        if skip_deps:
            self.assertFalse((self.root / "deps").exists())
            self.assertIn("降级", output)
            self.assertNotIn("=== 安装完成 ===", output)
        else:
            self.check_deps()
        summary = self.summary()
        self.assertEqual(summary["python"], str(self.selected))
        expected = ["[my python.cmd]", "--version"]
        expected += ["[my python.cmd]", "-I", "-B", "-c", "import sys"]
        expected += ["[my python.cmd]", "-c", "import mcp"] * (1 if skip_deps else 2)
        manifest = self.state / "shared-skills-manifest.json"
        if not skip_skills:
            self.assertEqual(json.loads(manifest.read_bytes())["managed_directories"], ["stub"])
            self.assertTrue((self.root / "out/shared skills/stub/demo.txt").is_file())
            self.assertTrue(Path(summary["shared_receipt"]).is_file())
        else:
            self.assertFalse((self.root / "out/shared skills").exists())
            self.assertIsNone(summary["shared_receipt"])
        self.assertTrue(Path(summary["agent_receipt"]).is_file())
        self.assertEqual(self.calls, expected)
        self.assertEqual(summary["shared_skills_manifest"], None if skip_skills else str(manifest))
        self.assertEqual(summary["degraded"], skip_deps)
        services = ["seep-js-reverse"] if skip_deps else ["seep", "seep-js-reverse"]
        self.assertEqual(summary["mcp_services"], services)
        configs = json.loads((self.state / "kettu-mcp-add.json").read_text(encoding="utf-8-sig"))
        pi = json.loads((self.agent / "mcp.json").read_text(encoding="utf-8-sig"))["mcpServers"]
        self.assertEqual(list(configs), services)
        self.assertEqual(list(pi), services)
        if not skip_deps:
            self.assertEqual(pi["seep"]["command"], str(self.selected))
            self.assertEqual(json.loads(configs["seep"])["mcpServers"]["seep"], pi["seep"])
        notes = next(self.state.glob("*.md")).read_text(encoding="utf-8-sig")
        self.assertTrue(summary['config_generated'])
        self.assertEqual(summary['pi_merge'], 'merged_or_preserved')
        self.assertEqual(summary['host_registration'], 'not_checked')
        self.assertEqual(summary['host_callable'], 'not_tested')
        self.assertEqual('SkipDeps' in summary['skipped_reasons'], skip_deps)
        self.assertIn(summary['recovery'], notes)
        self.assertNotIn('merge upstream/main', notes)
        self.assertIn("、".join(services), notes)
        self.assertNotIn("四项", notes)
        self.assertEqual("降级：" in notes, skip_deps)
        self.assertEqual("跳过共享技能" in notes, skip_skills)

    def test_skip_deps(self):
        self.check_missing(True, False)

    def test_skip_both(self):
        self.check_missing(True, True)

    def test_repair(self):
        self.check_missing(False, False)

    def test_repair_skip_skills(self):
        self.check_missing(False, True)


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell unavailable")
class WindowsPowerShell(Preflight, unittest.TestCase):
    shell = shutil.which("powershell.exe")


@unittest.skipUnless(os.name == "nt" and shutil.which("pwsh.exe"), "PowerShell 7 on Windows unavailable")
class PowerShell7(Preflight, unittest.TestCase):
    shell = shutil.which("pwsh.exe")


if __name__ == "__main__":
    unittest.main()
