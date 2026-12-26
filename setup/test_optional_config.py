"""仅运行临时副本中的配置段，以虚构条目验证 PowerShell 到合并器的契约。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SHELLS = [exe for exe in map(shutil.which, ("powershell", "pwsh")) if exe]
RECEIPT = ".seep-install-receipt.json"


@unittest.skipUnless(SHELLS, "需要 PowerShell")
class OptionalConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="optional-config-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        setup = self.root / "copy here"
        setup.mkdir()
        shutil.copyfile(HERE / "mcp-merge.py", setup / "mcp-merge.py")
        shutil.copyfile(HERE / "install_receipt.py", setup / "install_receipt.py")
        self.caller = setup / "parent.ps1"
        self.caller.write_text("""
$ErrorActionPreference = 'Stop'
try {
    & (Join-Path $PSScriptRoot 'install-ida.ps1') 2>&1 | ForEach-Object { Write-Host $_ }
} catch {
    exit 17
}
exit 0
""", encoding="utf-8-sig")
        self.script = setup / "install-ida.ps1"
        script = (HERE / self.script.name).read_text(encoding="utf-8-sig")
        prefix = script[:script.index("function Write-Ok")]
        config = script[script.index("function Write-OptionalConfig"):]
        self.script.write_text(prefix + r"""
function Write-Ok($m) { Write-Host $m }
$idaPy = 'D:\虚构 目录\fixture.exe'
$serverArgs = @('示例 参数')
""" + config, encoding="utf-8-sig")
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.agent = self.root / "临时 [agent]"
        self.env = os.environ.copy()
        for key in ("SEEP_AGENT_DIR", "PI_CODING_AGENT_DIR", "SEEP_IDA_ROOT"):
            self.env.pop(key, None)
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
            self.env[key] = str(self.profile)
        self.env["SEEP_PYTHON"] = sys.executable

    def invoke(self, shell, *, parent=False, code=0, **env):
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(self.caller if parent else self.script)],
                                cwd=self.root, capture_output=True, env={**self.env, **env})
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertNotIn(b"private-value", result.stdout + result.stderr)

    def snapshot(self, agent):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in agent.rglob("*")}

    def test_root_precedence_and_staging_directory(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                base = self.root / Path(shell).stem
                agent = base / "临时 [agent]"
                agent.mkdir(parents=True)
                (agent / "mcp.json").write_bytes(b'{"mcpServers":{}}')
                pi = base / "pi root"
                profile = base / ".pi" / "agent"
                self.invoke(shell, SEEP_AGENT_DIR=str(agent.relative_to(self.root)),
                            PI_CODING_AGENT_DIR=str(pi), USERPROFILE=str(base))
                self.assertFalse(pi.exists())
                self.assertFalse(profile.exists())
                self.invoke(shell, PI_CODING_AGENT_DIR=str(pi.relative_to(self.root)), USERPROFILE=str(base))
                self.assertFalse(profile.exists())
                self.invoke(shell, USERPROFILE=str(base))
                for directory in (agent, pi, profile):
                    data = json.loads((directory / "mcp.json").read_bytes())
                    self.assertEqual(list(data["mcpServers"]), ["ida"])
                    item = data["mcpServers"]["ida"]
                    self.assertEqual(item["command"], "D:/虚构 目录/fixture.exe")
                    self.assertEqual(item["args"], ["示例 参数"])

    def test_deep_fields_backup_disabled_retry_and_alias(self):
        self.agent.mkdir()
        path = self.agent / "mcp.json"
        deep = "private-value"
        for _ in range(24):
            deep = {"more": [deep]}
        original = {"mcpServers": {"other": {"url": "fixture", "data": deep}}, "metadata": deep}
        for shell in SHELLS:
            with self.subTest(shell=shell):
                before = json.dumps(original).encode("utf-8-sig")
                path.write_bytes(before)
                self.invoke(shell, SEEP_AGENT_DIR=str(self.agent))
                self.assertIn(before, [p.read_bytes() for p in self.agent.glob("backup-*/mcp.json")])
                receipt = (self.agent / RECEIPT).read_bytes()
                self.assertNotIn(b"private-value", receipt)
                self.assertEqual(len(json.loads(receipt)["config"]["mcpServers"]), 1)
                snapshot = self.snapshot(self.agent)
                self.invoke(shell, parent=True, SEEP_AGENT_DIR=str(self.agent))
                self.assertEqual(self.snapshot(self.agent), snapshot)
                actual = json.loads(path.read_bytes())
                entry = actual["mcpServers"].pop("ida")
                self.assertEqual(actual, original)
                for name in ("ida", "seep-ida"):
                    item = {**entry, "disabled": True, "env": {"KEY": "private-value"}, "custom": deep}
                    path.write_bytes(json.dumps({"mcpServers": {name: item}}).encode("utf-8-sig"))
                    snapshot = self.snapshot(self.agent)
                    self.invoke(shell, parent=True, SEEP_AGENT_DIR=str(self.agent))
                    self.assertEqual(self.snapshot(self.agent), snapshot)

    def test_invalid_and_conflicting_inputs_do_not_write(self):
        self.agent.mkdir()
        path = self.agent / "mcp.json"
        for shell in SHELLS:
            for raw in (b'{', b'{"k":1,"k":2}', b'{"mcpServers":[]}', b'{"McpServers":{}}',
                        b'{"mcpServers":{"ida":{"command":"private-value"}}}'):
                with self.subTest(shell=shell, raw=raw):
                    path.write_bytes(raw)
                    snapshot = self.snapshot(self.agent)
                    self.invoke(shell, code=1, SEEP_AGENT_DIR=str(self.agent))
                    self.assertEqual(self.snapshot(self.agent), snapshot)

    def test_parent_receives_both_preflight_and_receipt_failures(self):
        self.agent.mkdir()
        for shell in SHELLS:
            for broken_receipt in (False, True):
                with self.subTest(shell=shell, broken_receipt=broken_receipt):
                    path = self.agent / "mcp.json"
                    path.write_bytes(b'{}' if broken_receipt else b'{"mcpServers":{"ida":{"command":"other"}}}')
                    receipt = self.agent / RECEIPT
                    if broken_receipt:
                        receipt.write_bytes(b'{')
                    snapshot = self.snapshot(self.agent)
                    self.invoke(shell, parent=True, code=17, SEEP_AGENT_DIR=str(self.agent))
                    self.assertEqual(self.snapshot(self.agent), snapshot)
                    receipt.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
