"""Offline, ordinary-file regressions for the Windows Pi installer."""

from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SETUP = Path(__file__).resolve().parent
MARKER = "fixture-private-value-7fd82"
TEMPLATE = {
    "mcpServers": {
        "seep": {"command": "<SEEP_PYTHON>", "args": ["<SEEP_ROOT>/Tool/mcp/stub.py"]},
        "js-reverse": {"command": "node", "args": ["fixture.js"]},
        "playwright": {"command": "npx", "args": ["fixture-browser"]},
    }
}


def encode(data):
    # A no-op must preserve user formatting, including the trailing CRLF.
    return (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\r\n").encode("utf-8")


class PiPreservation:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=SETUP.parent, prefix="pi config ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for directory in ("setup", "Tool/mcp", "Tool/skill/demo", "Tool/prompts/extensions", "bin", "home", "tmp"):
            (self.root / directory).mkdir(parents=True)
        for name in ("install-pi.ps1", "mcp-merge.py", "install_receipt.py"):
            shutil.copyfile(SETUP / name, self.root / "setup" / name)
        self.files = {"seep-system.md": "prompts/SYSTEM.md", "AGENTS.md": "prompts/AGENTS.md",
                      "extensions/demo.ts": "prompts/extensions/demo.ts", "skills/demo/x": "skill/demo/x"}
        for source in self.files.values():
            (self.root / "Tool" / source).write_bytes(source.encode())
        (self.root / "Tool/mcp/mcp.json.template").write_bytes(encode(TEMPLATE))
        (self.root / "Tool/mcp/stub.py").write_text("raise SystemExit(91)\n", encoding="ascii")

        # Run the real Python helper, but satisfy the dependency probe locally.
        tools = self.root / "bin"
        (tools / "mcp.py").touch()
        for command in ("pi", "npm", "npx", "node"):
            (tools / (command + ".cmd")).write_text(
                '@echo off\n@echo invoked>>"%TEMP%\\unexpected-tool"\n@exit /b 91\n', encoding="ascii")
        home = str(self.root / "home")
        scratch = str(self.root / "tmp")
        self.env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")}
        self.env.update(
            PATH=str(tools),
            HOME=home, USERPROFILE=home, APPDATA=home, LOCALAPPDATA=home,
            TMP=scratch, TEMP=scratch, PSModuleAnalysisCachePath=str(self.root / "tmp/cache"),
            POWERSHELL_UPDATECHECK="Off", POWERSHELL_TELEMETRY_OPTOUT="1",
            SEEP_PYTHON=sys.executable, PYTHONPATH=str(tools), PYTHONNOUSERSITE="1",
            PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
        )

    def install(self, agent):
        result = subprocess.run(
            [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(self.root / "setup/install-pi.ps1"), "-SkipPackages"],
            cwd=self.root, env={**self.env, "SEEP_AGENT_DIR": str(agent)},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
        )
        self.assertFalse((self.root / "tmp/unexpected-tool").exists(), "unexpected tool invocation")
        self.assertFalse(MARKER.encode() in result.stdout.replace(b"\0", b""),
                         "installer disclosed private configuration in stdout or stderr")
        return result.returncode

    def fresh_config(self):
        agent = self.root / "first install"
        self.assertEqual(self.install(agent), 0, "clean install failed")
        mcp = json.loads((agent / "mcp.json").read_bytes())
        settings = json.loads((agent / "settings.json").read_bytes())
        self.assertTrue(TEMPLATE["mcpServers"].keys() <= mcp["mcpServers"].keys())
        self.assertIsInstance(settings["packages"], list)
        self.assertTrue(settings["packages"])
        return mcp, settings

    def test_ordinary_files_preserve_legacy_and_unrelated_files(self):
        agent = self.root / "ordinary files"
        (agent / "skills/demo").mkdir(parents=True)
        (agent / "skills/demo/personal").write_bytes(b"local")
        (agent / "SYSTEM.md").write_bytes(b"legacy")
        for _ in range(2):
            self.assertEqual(self.install(agent), 0)
            self.assertEqual((agent / "SYSTEM.md").read_bytes(), b"legacy")
            self.assertEqual((agent / "skills/demo/personal").read_bytes(), b"local")
            for name, source in self.files.items():
                self.assertEqual((agent / name).read_bytes(), source.encode())

    def test_file_conflict_stops_before_config_merge(self):
        for name in self.files:
            with self.subTest(name=name):
                agent = Path(tempfile.mkdtemp(dir=self.root))
                (agent / name).parent.mkdir(parents=True, exist_ok=True)
                originals = {name: MARKER.encode(), "mcp.json": b'{}', "settings.json": b'{}'}
                for filename, data in originals.items():
                    (agent / filename).write_bytes(data)
                before = set(agent.rglob("*"))
                self.assertNotEqual(self.install(agent), 0)
                self.assertEqual(set(agent.rglob("*")), before)
                for filename, data in originals.items():
                    self.assertEqual((agent / filename).read_bytes(), data)

    def test_late_config_failure_rolls_back_one_batch(self):
        agent = self.root / "locked settings"
        agent.mkdir()
        originals = {"mcp.json": b'{}\r\n', "settings.json": b'{"packages": []}\r\n'}
        for name, data in originals.items():
            (agent / name).write_bytes(data)
        # Windows permits reads and backups but blocks replacement of this open file.
        with (agent / "settings.json").open("rb"):
            self.assertNotEqual(self.install(agent), 0)
        backup, = agent.glob("backup-*")
        for name, data in originals.items():
            self.assertEqual((backup / name).read_bytes(), data)
            self.assertEqual((agent / name).read_bytes(), data)
        for name in (*self.files, ".seep-install-receipt.json"):
            self.assertFalse((agent / name).exists(), name)
        self.assertEqual(self.install(agent), 0)
        self.assertTrue(json.loads((agent / "settings.json").read_bytes())["packages"])

    def test_pipeline_requires_exact_success_and_identical_defaults(self):
        # Both stubs record stdin before returning a controlled native status and response.
        probe = r'''
from pathlib import Path
import os, sys
if '--check' in sys.argv:
    print('OK')
    sys.exit(0)
phase = 'check' if 'protect-pi' in sys.argv else 'apply'
if phase == 'apply':
    assert '--defaults' in sys.argv
else:
    assert '--backup-dir' not in sys.argv
Path(phase).write_bytes(sys.stdin.buffer.read())
if phase == os.environ['FAIL_PHASE']:
    print(os.environ['RESPONSE'])
    sys.exit(int(os.environ['STATUS']))
print('OK')
'''
        for name in ("mcp-merge.py", "install_receipt.py"):
            (self.root / "setup" / name).write_text(probe, encoding="utf-8")
        agent = self.root / "unused"
        for phase, response, status in (("check", "OK\nOK", 0), ("apply", "OK", 7), ("apply", "ok", 0)):
            with self.subTest(phase=phase, response=response, status=status):
                self.env.update(FAIL_PHASE=phase, RESPONSE=response, STATUS=str(status))
                (self.root / "apply").unlink(missing_ok=True)
                self.assertNotEqual(self.install(agent), 0)
                checked = (self.root / "check").read_bytes()
                self.assertIn("packages", json.loads(checked.decode("utf-8")))
                if phase == "check":
                    self.assertFalse((self.root / "apply").exists())
                else:
                    self.assertEqual((self.root / "apply").read_bytes(), checked)
                self.assertFalse(agent.exists())

    def test_merge_preserves_user_servers_and_fields(self):
        defaults, _ = self.fresh_config()
        for existing, missing in (("seep", "js-reverse"), ("js-reverse", "seep")):
            with self.subTest(existing=existing):
                agent = self.root / existing
                agent.mkdir()
                config = deepcopy(defaults)
                config["preferences"] = {"notes": [None, "本地", {"active": True}]}
                servers = config["mcpServers"]
                del servers[missing]
                servers[existing]["custom"] = {"enabled": False, "labels": ["用户"]}
                servers[existing].setdefault("env", {})["USER_TOKEN"] = MARKER
                servers["playwright"] = {"command": "my-browser", "args": [], "env": {"TOKEN": MARKER}}
                servers["third-party"] = {"command": "fixture", "args": ["one"], "env": {"KEY": MARKER}}
                path = agent / "mcp.json"
                path.write_bytes(encode(config))
                self.assertEqual(self.install(agent), 0)
                actual = json.loads(path.read_bytes())
                self.assertEqual(actual["mcpServers"].pop(missing), defaults["mcpServers"][missing])
                self.assertTrue(actual == config, "merge changed existing user data")

    def test_settings_preserve_package_records_and_preferences(self):
        _, defaults = self.fresh_config()
        agent = self.root / "existing"
        agent.mkdir()
        path = agent / "settings.json"
        records = ["npm:fixture", {"source": "npm:fixture-object", "extensions": ["local.ts"]}]
        preferences = {"theme": "自定义", "options": {"enabled": False}}
        path.write_bytes(encode({**preferences, "packages": records}))
        self.assertEqual(self.install(agent), 0)
        actual = json.loads(path.read_bytes())
        packages = actual.pop("packages")
        self.assertEqual(actual, preferences)
        self.assertCountEqual(packages, records + defaults["packages"])

    def test_unchanged_files_keep_exact_bytes(self):
        mcp, settings = self.fresh_config()
        agent = self.root / "first install"
        originals = {"mcp.json": encode(mcp), "settings.json": encode(settings)}
        for name, data in originals.items():
            (agent / name).write_bytes(data)
        self.assertEqual(self.install(agent), 0)
        for name, data in originals.items():
            with self.subTest(file=name):
                self.assertTrue((agent / name).read_bytes() == data, "unchanged JSON was rewritten")

    def assert_rejected(self, name, payload):
        agent = Path(tempfile.mkdtemp(dir=self.root))
        # The other file is valid but needs additions. A partial commit is observable.
        originals = {
            "mcp.json": encode({"mcpServers": {"local": {"command": "fixture"}}, "key": MARKER}),
            "settings.json": encode({"packages": ["npm:local"], "key": MARKER}),
        }
        originals[name] = payload
        for filename, data in originals.items():
            (agent / filename).write_bytes(data)
        code = self.install(agent)
        changed = [filename for filename, data in originals.items()
                   if not (agent / filename).is_file() or (agent / filename).read_bytes() != data]
        self.assertTrue(code != 0 and not changed, f"exit={code}, changed={changed}")
        self.assertEqual(set(agent.iterdir()), {agent / name for name in originals})

    def test_invalid_json_and_duplicate_keys(self):
        for name in ("mcp.json", "settings.json"):
            for case, payload in (
                ("truncated", b'{"key":"' + MARKER.encode() + b'",'),
                ("duplicate", b'{"other":{"key":"' + MARKER.encode() + b'","key":2}}'),
                ("array root", encode([{"key": MARKER}])),
            ):
                with self.subTest(file=name, case=case):
                    self.assert_rejected(name, payload)

    def test_invalid_server_types(self):
        for case, servers in (
            ("collection", []), ("entry", {"local": MARKER}),
            ("command", {"local": {"command": [MARKER]}}),
            ("arguments", {"local": {"command": "fixture", "args": MARKER}}),
        ):
            with self.subTest(case=case):
                self.assert_rejected("mcp.json", encode({"mcpServers": servers, "key": MARKER}))

    def test_invalid_package_types(self):
        for case, packages in (("collection", MARKER), ("entry", [42])):
            with self.subTest(case=case):
                self.assert_rejected("settings.json", encode({"packages": packages, "key": MARKER}))

    def test_conflicting_launch_fields(self):
        mcp, _ = self.fresh_config()
        for name in ("seep", "js-reverse"):
            known = mcp["mcpServers"][name]
            for field, value in (("command", MARKER), ("args", known["args"] + [MARKER])):
                with self.subTest(server=name, field=field):
                    entry = {**known, field: value}
                    self.assert_rejected("mcp.json", encode({"mcpServers": {name: entry}}))


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell unavailable")
class WindowsPowerShell(PiPreservation, unittest.TestCase):
    shell = shutil.which("powershell.exe")


@unittest.skipUnless(os.name == "nt" and shutil.which("pwsh.exe"), "PowerShell 7 unavailable")
class PowerShell7(PiPreservation, unittest.TestCase):
    shell = shutil.which("pwsh.exe")


if __name__ == "__main__":
    unittest.main()
