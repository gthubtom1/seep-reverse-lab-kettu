import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Tool" / "scripts" / "case-init.ps1"
HOST = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(HOST, "PowerShell is required for case-init integration tests")
class CaseInitFilesTests(unittest.TestCase):
    def run_case(self, root, name, script=SCRIPT):
        return subprocess.run(
            [HOST, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
             "-ProjectRoot", str(root), "-CaseName", name],
            text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
        )

    def make_copy(self, temp, transform=None):
        copy_root = Path(temp) / "script-copy"
        scripts = copy_root / "Tool" / "scripts"
        (scripts / "lib").mkdir(parents=True)
        source = SCRIPT.read_text(encoding="utf-8-sig")
        if transform:
            source = transform(source)
        (scripts / "case-init.ps1").write_text(source, encoding="utf-8-sig")
        for name in ("WorkRoot.ps1", "HostRuntime.ps1"):
            shutil.copy2(SCRIPT.parent / "lib" / name, scripts / "lib" / name)
        return scripts / "case-init.ps1"

    def assert_no_stage(self, root):
        work = root / "work"
        self.assertFalse(work.exists() and list(work.glob(".case-init-*")))

    def test_new_case_publishes_complete_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            result = self.run_case(root, "fictional-case")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            case = root / "work" / "fictional-case"
            self.assertEqual(
                {p.name for p in case.iterdir()},
                {"evidence", "notes", "report", "scope.md", "timeline.md", "workitems.md", "README.md"},
            )
            self.assertIn("CASE ->", result.stdout)
            self.assert_no_stage(root)

    def test_duplicate_directory_preserves_every_byte(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            case = root / "work" / "fictional-case"
            case.mkdir(parents=True)
            original = case / "scope.md"
            original.write_bytes(b"preserve\x00these bytes\xff")
            before = original.read_bytes()
            result = self.run_case(root, "fictional-case")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(original.read_bytes(), before)
            self.assertEqual(list(case.iterdir()), [original])
            self.assert_no_stage(root)

    def test_existing_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            work = root / "work"
            work.mkdir(parents=True)
            target = work / "fictional-case"
            target.write_bytes(b"keep file exactly")
            before = target.read_bytes()
            result = self.run_case(root, "fictional-case")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(target.read_bytes(), before)
            self.assert_no_stage(root)

    def test_existing_link_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            work = root / "work"
            work.mkdir(parents=True)
            protected = Path(temp) / "protected"
            protected.mkdir()
            marker = protected / "marker.bin"
            marker.write_bytes(b"link target remains")
            target = work / "fictional-case"
            try:
                target.symlink_to(protected, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")
            result = self.run_case(root, "fictional-case")
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(target.is_symlink())
            self.assertEqual(marker.read_bytes(), b"link target remains")
            self.assert_no_stage(root)

    def test_interruption_cleans_only_staging_tree(self):
        def interrupt(source):
            needle = "[System.IO.File]::WriteAllText((Join-Path $stageRoot 'scope.md'), $scope, $utf8)"
            return source.replace(needle, needle + "\n    throw 'injected interruption'", 1)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            script = self.make_copy(temp, interrupt)
            result = self.run_case(root, "fictional-case", script)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "work" / "fictional-case").exists())
            self.assert_no_stage(root)

    def test_racing_target_claim_is_not_nested_or_modified(self):
        def race(source):
            needle = "[System.IO.Directory]::Move($stageRoot, $caseRoot)"
            injected = "[void][System.IO.Directory]::CreateDirectory($caseRoot)\n[System.IO.File]::WriteAllBytes((Join-Path $caseRoot 'racer.bin'), [byte[]](7, 0, 9))\n" + needle
            return source.replace(needle, injected, 1)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            script = self.make_copy(temp, race)
            result = self.run_case(root, "fictional-case", script)
            self.assertNotEqual(result.returncode, 0)
            case = root / "work" / "fictional-case"
            self.assertEqual([p.name for p in case.iterdir()], ["racer.bin"])
            self.assertEqual((case / "racer.bin").read_bytes(), bytes((7, 0, 9)))
            self.assert_no_stage(root)


if __name__ == "__main__":
    unittest.main()
