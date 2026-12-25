#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Temporary-root regression: preview purity, body parity and idempotent writes.

Uses harmless placeholder instructions and captures all generator output. Python
always runs; PowerShell 5.1 and 7 each run when installed.
Run: python setup/test_config_parity.py (exit 0 on success, 1 on failure).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
GEN_PY = HERE / "generate-configs.py"
GEN_PS1 = HERE / "generate-configs.ps1"
PRODUCTS = (Path("setup/cordis.generated.yml"), Path("AGENTS.md"))
FIRST_HEADER = "[1/2] 正在生成 DeepSeek Harness (DSH) 官方补丁 (cordis.generated.yml)..."
SECOND_HEADER = "[2/2] 在项目根生成 AGENTS.md（DSH 自动读取的指令入口）..."
PLACEHOLDER = "# Placeholder instructions\n中文 fixture text\nCaseSensitive\n\n"
STAMP = 946684800000000000


def normalize(data: bytes, root: Path) -> bytes:
    """Replace only the temporary root; compare all other bytes unchanged."""
    return data.replace(root.as_posix().encode("utf-8"), b"<ROOT>")


def snapshot(root: Path) -> dict:
    """Include directories so even empty-directory changes are detected."""
    result = {}
    for path in (root, *sorted(root.rglob("*"))):
        result[path.relative_to(root).as_posix()] = (
            path.read_bytes() if path.is_file() else None,
            path.stat().st_mtime_ns,
        )
    return result


class GeneratorTests:
    """Run the same temporary-root behavior checks for each available engine."""

    engine = None

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="seep-gen-")
        self.addCleanup(self.temp.cleanup)
        self.make_root("default")

    def make_root(self, name):
        self.root = Path(self.temp.name) / ("空格 中文 [a] " + name)
        (self.root / "Tool/prompts").mkdir(parents=True)
        self.source = self.root / "Tool/prompts/AGENTS.md"

    def fixture(self, newline="\n", bom=False):
        data = PLACEHOLDER.replace("\n", newline).encode("utf-8")
        self.source.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data)

    def run_generator(self, mode="all", preview=False, engine=None):
        engine = engine or self.engine
        if engine == "python":
            cmd = [sys.executable, str(GEN_PY), "--root", str(self.root),
                   "--dsh-skills", mode]
            if preview:
                cmd.append("--print-only")
        else:
            cmd = [engine, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                   "Bypass", "-File", str(GEN_PS1), "-Root", str(self.root),
                   "-DshSkills", mode]
            if preview:
                cmd.append("-PrintOnly")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run(cmd, cwd=self.root, env=env, capture_output=True,
                              timeout=45)
        # Never echo captured bodies, including failure output.
        self.assertEqual(proc.returncode, 0, "generator exit code: %s" % proc.returncode)
        self.assertEqual(proc.stderr, b"", "generator wrote stderr")
        return proc.stdout.decode("utf-8-sig").replace("\r\n", "\n")

    def preview_bodies(self, mode):
        before = snapshot(self.root)
        output = self.run_generator(mode, preview=True)
        self.assertEqual(snapshot(self.root), before, "preview changed filesystem")
        self.assertEqual(output.count(FIRST_HEADER), 1)
        self.assertEqual(output.count(SECOND_HEADER), 1)
        first, second = output.split(FIRST_HEADER + "\n", 1)[1].split(
            "\n" + SECOND_HEADER + "\n", 1)
        # Remove only the newline added by print/Write-Host, preserving body tails.
        self.assertTrue(first.endswith("\n"))
        self.assertTrue(second.endswith("\n"))
        return first[:-1].encode("utf-8"), second[:-1].encode("utf-8")

    def products(self):
        return tuple((self.root / rel).read_bytes() for rel in PRODUCTS)

    def stamp_products(self):
        for rel in PRODUCTS:
            os.utime(self.root / rel, ns=(STAMP, STAMP))

    def test_preview_matches_generation(self):
        for mode in ("all", "none"):
            for label, newline, bom in (("lf", "\n", False),
                                        ("crlf", "\r\n", False),
                                        ("bom", "\r\n", True)):
                with self.subTest(mode=mode, newline=label):
                    self.make_root(mode + label)
                    self.fixture(newline, bom)
                    preview = self.preview_bodies(mode)
                    self.assertFalse((self.root / "setup").exists())
                    self.assertFalse((self.root / "AGENTS.md").exists())
                    (self.root / "setup").mkdir()
                    self.run_generator(mode)
                    self.assertEqual(self.products(), preview)
                    yaml, agents = self.products()
                    self.assertEqual(agents, PLACEHOLDER.encode("utf-8"))
                    self.assertNotIn(b"\r", yaml)
                    self.assertFalse(yaml.startswith(b"\xef\xbb\xbf"))
                    self.assertEqual(b"- id: skill-filesystem" in yaml, mode == "all")
                    self.assertEqual(b"- id: tool-skill" in yaml, mode == "all")

    def test_mixed_newlines_without_final_newline(self):
        self.source.write_bytes(b"# Placeholder\r\nfirst\nlast")
        preview = self.preview_bodies("none")
        (self.root / "setup").mkdir()
        self.run_generator("none")
        self.assertEqual(self.products(), preview)
        self.assertEqual(self.products()[1], b"# Placeholder\nfirst\nlast")

    def test_preview_preserves_existing_sentinels(self):
        self.fixture()
        (self.root / "setup").mkdir()
        for rel in PRODUCTS:
            (self.root / rel).write_bytes(b"sentinel\x00\xff\r\n")
        self.stamp_products()
        for mode in ("all", "none"):
            with self.subTest(mode=mode):
                preview = self.preview_bodies(mode)
                self.assertEqual(preview[1], PLACEHOLDER.encode("utf-8"))
                self.assertNotIn(b"sentinel", preview[0])

    def test_repeated_generation_preserves_mtime(self):
        self.fixture()
        (self.root / "setup").mkdir()
        for mode in ("all", "none"):
            with self.subTest(mode=mode):
                self.run_generator(mode)
                self.stamp_products()
                before = snapshot(self.root)
                self.assertEqual(self.preview_bodies(mode), self.products())
                self.run_generator(mode)
                self.run_generator(mode)
                self.assertEqual(snapshot(self.root), before)

    def test_equivalent_bom_crlf_files_are_not_rewritten(self):
        for mode in ("all", "none"):
            with self.subTest(mode=mode):
                self.make_root("equivalent-" + mode)
                self.fixture()
                (self.root / "setup").mkdir()
                self.run_generator(mode)
                for rel in PRODUCTS:
                    path = self.root / rel
                    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(
                        b"\n", b"\r\n"))
                self.stamp_products()
                before = snapshot(self.root)
                self.run_generator(mode)
                self.assertEqual(snapshot(self.root), before)

    def test_case_only_source_change_is_written(self):
        self.fixture()
        (self.root / "setup").mkdir()
        self.run_generator()
        self.source.write_bytes(PLACEHOLDER.replace("CaseSensitive", "casesensitive").encode("utf-8"))
        preview = self.preview_bodies("all")
        self.run_generator()
        self.assertEqual(self.products(), preview)
        self.assertIn(b"casesensitive", self.products()[1])

    def test_missing_source_skips_agents(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                self.make_root("missing-" + str(existing))
                dest = self.root / "AGENTS.md"
                if existing:
                    dest.write_bytes(b"keep existing placeholder\r\n")
                    os.utime(dest, ns=(STAMP, STAMP))
                before = snapshot(self.root)
                output = self.run_generator(preview=True)
                self.assertEqual(snapshot(self.root), before)
                self.assertIn("[!!]", output)
                self.assertFalse((self.root / PRODUCTS[0]).exists())
                (self.root / "setup").mkdir()
                self.run_generator()
                self.assertTrue((self.root / PRODUCTS[0]).is_file())
                self.assertEqual(dest.exists(), existing)
                if existing:
                    self.assertEqual((dest.read_bytes(), dest.stat().st_mtime_ns),
                                     before["AGENTS.md"])

    def check_cross_engine_byte_parity(self):
        for mode in ("all", "none"):
            with self.subTest(mode=mode):
                self.make_root("parity-" + mode)
                self.fixture("\r\n", bom=True)
                (self.root / "setup").mkdir()
                self.run_generator(mode, engine="python")
                expected = tuple(normalize(data, self.root) for data in self.products())
                for rel in PRODUCTS:
                    (self.root / rel).unlink()
                self.run_generator(mode)
                actual = tuple(normalize(data, self.root) for data in self.products())
                self.assertEqual(actual, expected)


def main() -> int:
    suite = unittest.TestSuite()
    engines = [("Python", "python")]
    for label, command in (("PowerShell51", "powershell"), ("PowerShell7", "pwsh")):
        path = shutil.which(command)
        if path:
            engines.append((label, path))
        else:
            print("[SKIP] %s unavailable; Python tests still run" % label)
    for label, engine in engines:
        attributes = {"engine": engine}
        if engine != "python":
            attributes["test_cross_engine_byte_parity"] = (
                GeneratorTests.check_cross_engine_byte_parity)
        case = type(label, (GeneratorTests, unittest.TestCase), attributes)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
