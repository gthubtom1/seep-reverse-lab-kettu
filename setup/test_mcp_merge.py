#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线契约测试。运行 python setup/test_mcp_merge.py。"""

from __future__ import annotations

import codecs
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

MERGE = Path(__file__).resolve().with_name("mcp-merge.py")
TEMPLATE = {
    "mcpServers": {
        "seep": {"command": "<SEEP_PYTHON>", "args": ["<SEEP_ROOT>/fixture.py"],
                 "env": {"TEST": "default"}},
        "js-reverse": {"command": "fake-js", "args": ["fixture"]},
        "playwright": {"command": "fake-browser"},
        "ida": {"command": "<IDA_PYTHON>", "args": ["<IDA_ROOT>/fixture.py"]},
    }
}


class MergeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="merge-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.template = self.root / "fixture.json"
        self.template.write_text(json.dumps(TEMPLATE), encoding="utf-8")
        self.target = self.root / "agent" / "mcp.json"
        self.target.parent.mkdir()
        self.env = os.environ.copy()
        self.env.pop("SEEP_IDA_ROOT", None)
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
            self.env[key] = str(self.root)

    def run_merge(self, *options, failure=None):
        cmd = [sys.executable, "-I", "-B", "-X", "utf8"]
        if failure:
            # 在独立进程中注入文件系统错误，仍经过真实的 CLI 参数解析和退出流程。
            cmd.extend(["-c", """
import runpy, sys
from unittest.mock import patch
operation = sys.argv.pop(1)
sys.argv.pop(0)
with patch(operation, side_effect=OSError('simulated failure')):
    runpy.run_path(sys.argv[0], run_name='__main__')
""", failure])
        cmd.extend([str(MERGE), "--root", str(self.root), "--python", r"C:\Py\python.exe",
                    "--template", str(self.template), "--target", str(self.target),
                    "--json", *options])
        return subprocess.run(cmd, env=self.env, cwd=self.root, capture_output=True,
                              text=True, encoding="utf-8")

    def success(self, *options):
        proc = self.run_merge(*options)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(set(result), {"target", "unchanged", "backup", "added",
                                       "updated", "preserved", "keys"})
        self.assertEqual(result["target"], str(self.target))
        return result

    def seed(self, data):
        self.target.write_bytes(json.dumps(data, ensure_ascii=False).encode())

    def read(self):
        return json.loads(self.target.read_text(encoding="utf-8-sig"))

    def snapshot(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) if path.is_file() else None
                for path in self.root.rglob("*")}

    def rejected(self, *options, code=1, message="[ERROR]", failure=None):
        before = self.snapshot()
        proc = self.run_merge(*options, failure=failure)
        self.assertEqual(self.snapshot(), before, proc.stderr)
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertIn(message, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_broken_json(self):
        self.target.write_bytes(b'{ this is not json')
        self.rejected()

    def test_single_element_root_array(self):
        self.seed([{"mcpServers": {}}])
        self.rejected()

    def test_servers_array(self):
        self.seed({"mcpServers": [{"command": "fake"}]})
        self.rejected()

    def test_third_party_conflict(self):
        self.seed({"mcpServers": {"js-reverse": {"command": "fake-other"}}})
        self.rejected(message="js-reverse")

    def test_first_install(self):
        result = self.success()
        self.assertIsNone(result["backup"])
        self.assertFalse(result["unchanged"])
        self.assertEqual(result["added"], ["js-reverse", "playwright", "seep"])
        servers = self.read()["mcpServers"]
        self.assertEqual(sorted(servers), result["added"])
        self.assertEqual(result["keys"], sorted(servers))
        self.assertEqual(servers["seep"]["command"], "C:/Py/python.exe")
        self.assertEqual(servers["seep"]["args"], [self.root.as_posix() + "/fixture.py"])
        self.assertNotIn("ida", servers)

    def test_verified_update(self):
        old = {"command": "fake-old", "args": ["fixture-v1"]}
        previous = self.root / "previous.json"
        previous.write_text(json.dumps({"mcpServers": {"seep": old}}), encoding="utf-8")
        user = {"env": {"TEST": "mine"}, "cwd": "my-dir", "disabled": True,
                "timeout": 9000, "custom": [3, {"extra": None}]}
        self.seed({"mcpServers": {"seep": {**old, **user}}})
        before = self.target.read_bytes()
        result = self.success("--previous-template", str(previous))
        self.assertEqual(result["updated"], ["seep"])
        self.assertEqual(self.read()["mcpServers"]["seep"], {
            **user, "command": "C:/Py/python.exe", "args": [self.root.as_posix() + "/fixture.py"]})
        self.assertEqual(Path(result["backup"]).read_bytes(), before)
        snapshot = self.snapshot()
        self.assertTrue(self.success("--previous-template", str(previous))["unchanged"])
        self.assertEqual(self.snapshot(), snapshot)

    def test_omitted_args_survive_verified_update_and_retry(self):
        old = {"command": "fake-old", "args": ["original"]}
        previous = self.root / "previous.json"
        previous.write_text(json.dumps({"mcpServers": {"seep": old}}), encoding="utf-8")
        self.seed({"mcpServers": {"seep": old}})
        self.template.write_text(json.dumps({"mcpServers": {"seep": {"command": "fake-new"}}}),
                                 encoding="utf-8")
        options = ("--previous-template", str(previous))
        self.assertEqual(self.success(*options)["updated"], ["seep"])
        self.assertEqual(self.read()["mcpServers"]["seep"], {**old, "command": "fake-new"})
        snapshot = self.snapshot()
        self.assertTrue(self.success(*options)["unchanged"])
        self.assertEqual(self.snapshot(), snapshot)

    def test_top_level_and_order(self):
        data = {"other": {"array": [3, 1, "二", 1, None, True]}}
        self.seed(data)
        self.success()
        merged = self.read()
        self.assertIn("seep", merged.pop("mcpServers"))
        self.assertEqual(merged, data)

    def test_deep_data(self):
        nested = "leaf"
        for _ in range(24):
            nested = {"keep": [nested]}
        self.seed({"nested": nested})
        self.success()
        self.assertEqual(self.read()["nested"], nested)
        self.assertIn("seep", self.read()["mcpServers"])

    def test_bom_and_retry(self):
        self.target.write_bytes(codecs.BOM_UTF8 + b'{"mcpServers":{"keepme":{"command":"x"}}}')
        before = self.target.read_bytes()
        first = self.success()
        self.assertEqual(Path(first["backup"]).read_bytes(), before)
        self.assertEqual(self.read()["mcpServers"]["keepme"], {"command": "x"})
        self.assertIn("seep", self.read()["mcpServers"])
        self.assertFalse(self.target.read_bytes().startswith(codecs.BOM_UTF8))
        os.utime(self.target, (1000000000, 1000000000))
        snapshot = self.snapshot()
        retry = self.success()
        self.assertTrue(retry["unchanged"])
        self.assertIsNone(retry["backup"])
        self.assertEqual(self.snapshot(), snapshot)

    def test_user_owned_managed_name(self):
        self.seed({"mcpServers": {"seep": {"command": "C:/Py/python.exe", "args": ["my-own"]}}})
        self.rejected(message="seep")
        self.rejected("--force", message="seep")

    def test_user_entries_and_dry_run(self):
        browser = {"command": "fake-local", "args": ["--extension"],
                   "env": {"PLAYWRIGHT_MCP_EXTENSION_TOKEN": "user-real-token"}}
        custom = {"command": "fake-custom"}
        self.seed({"mcpServers": {"x64dbg": custom, "playwright": browser}})
        before = self.snapshot()
        preview = self.success("--dry-run")
        self.assertEqual(preview["added"], ["js-reverse", "seep"])
        self.assertIsNone(preview["backup"])
        self.assertEqual(self.snapshot(), before)
        result = self.success()
        servers = self.read()["mcpServers"]
        self.assertEqual(servers["x64dbg"], custom)
        self.assertEqual(servers["playwright"], browser)
        self.assertEqual(servers["seep"]["command"], "C:/Py/python.exe")
        self.assertEqual(result["preserved"], ["playwright", "x64dbg"])
        self.assertNotIn("ida", servers)
        self.assertTrue(Path(result["backup"]).is_file())

    def test_unrepresentable_data(self):
        for raw in (b'', b'  ', b'{"x":"\xff"}', b'{"x":{"k":1,"k":2}}',
                    b'{"x":NaN}', b'{"x":1e400}', b'{"x":0.1234567890123456789}',
                    b'{"x":"\\ud800"}', b'{"mcpServers":null}',
                    b'{"mcpServers":{"seep":null}}', b'{"mcpServers":{"other":[]}}',
                    b'{"mcpServers":{"seep":{"command":"fake","args":null}}}'):
            with self.subTest(raw=raw):
                self.target.write_bytes(raw)
                self.rejected()

    def test_template_validation(self):
        self.seed({"mine": 1})
        for raw in (b'[]', b'{"mcpServers":null}', b'{"mcpServers":{"seep":{}}}',
                    b'{"mcpServers":{"seep":{"command":"\xff"}}}'):
            with self.subTest(raw=raw):
                self.template.write_bytes(raw)
                self.rejected(code=2)

    def test_previous_must_match_both_fields(self):
        previous = self.root / "previous.json"
        old = {"command": "fake-old", "args": ["original"]}
        previous.write_text(json.dumps({"mcpServers": {"seep": old}}), encoding="utf-8")
        for changed in ({"command": "my-own"}, {"args": ["other"]}):
            with self.subTest(changed=changed):
                self.seed({"mcpServers": {"seep": {**old, **changed}}})
                self.rejected("--previous-template", str(previous), message="seep")

    def test_target_is_not_ownership_evidence(self):
        self.seed({"mcpServers": {"seep": {"command": "my-own"}}})
        self.rejected("--previous-template", str(self.target), code=2)

    def test_shared_command_is_not_ownership_evidence(self):
        self.template.write_text(json.dumps({"mcpServers": {"seep": {"command": "fake"}}}),
                                 encoding="utf-8")
        self.seed({"mcpServers": {"seep": {"command": "fake", "args": ["my-own"]}}})
        self.rejected(message="seep")

    def test_ida_requires_separate_evidence(self):
        mine = {"command": "fake-private"}
        self.seed({"mcpServers": {"ida": mine}})
        self.success()
        self.assertEqual(self.read()["mcpServers"]["ida"], mine)
        self.rejected("--ida-root", str(self.root), message="ida")

    def test_force_boundaries(self):
        self.seed({"mcpServers": None})
        self.rejected("--force")
        self.target.write_bytes(b'{bad')
        self.rejected("--force", "--no-backup")
        snapshot = self.snapshot()
        self.assertIsNone(self.success("--force", "--dry-run")["backup"])
        self.assertEqual(self.snapshot(), snapshot)
        self.assertEqual(self.target.read_bytes(), b'{bad')
        result = self.success("--force")
        self.assertEqual(Path(result["backup"]).read_bytes(), b'{bad')
        self.assertIn("seep", self.read()["mcpServers"])

    def test_io_failure(self):
        self.seed({"mine": 1})
        for operation in ("os.fsync", "shutil.copy2", "os.replace"):
            with self.subTest(operation=operation):
                self.rejected(code=2, message="simulated failure", failure=operation)

    def test_second_write_failure_restores_existing_or_absent_file(self):
        guard = runpy.run_path(str(MERGE))
        backup = self.target.parent / "backup"
        backup.mkdir()
        settings = self.target.with_name("settings.json")
        for directory in (self.target.parent, backup):
            (directory / settings.name).write_bytes(b'{"packages":["local"]}\r\n')
        replace = os.replace

        def fail_settings(src, dst):
            if dst == settings:
                raise OSError("settings locked")
            replace(src, dst)

        defaults = {"mcpServers": {"sample": {"command": "fixture"}}, "packages": ["other"]}
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    for directory in (self.target.parent, backup):
                        (directory / self.target.name).write_bytes(codecs.BOM_UTF8 + b'{"old":1}\n')
                before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
                changes = guard["plan_pi_files"](self.target.parent, defaults)
                with patch("os.replace", side_effect=fail_settings), self.assertRaisesRegex(OSError, "locked"):
                    guard["apply_pi_files"](changes, backup)
                self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_changed_since_backup_rejects_both_files(self):
        backup = self.target.parent / "backup"
        backup.mkdir()
        settings = self.target.with_name("settings.json")
        (backup / settings.name).write_bytes(b'{}')
        settings.write_bytes(b'{"custom":true}')
        before = self.snapshot()
        result = subprocess.run([sys.executable, "-IB", str(MERGE), "protect-pi", str(self.target.parent),
                                 "--backup-dir", str(backup)], env=self.env, cwd=self.root, capture_output=True,
                                input=b'{"mcpServers":{"sample":{"command":"fixture"}},"packages":["other"]}')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"settings.json", result.stderr)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
