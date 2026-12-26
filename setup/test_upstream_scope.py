"""Local-only scope tests. All Git operations run in disposable repositories."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

if __package__:
    from .check_upstream_scope import confirm_update, records, validate_entry
else:
    from check_upstream_scope import confirm_update, records, validate_entry


GUARD = Path(__file__).resolve().with_name("check_upstream_scope.py")
TARGET = "fixture-b"
ROOT = f"Tool/upstream/{TARGET}"
INSIDE = f"{ROOT}/中文 原文.txt"
OUTSIDE = "其他 资料.txt"
CACHE = "setup/.upstream-shas.json"
RULES = "setup/upstream-rules.json"
AUTHORIZED = ["fixture-a", TARGET, "fixture-c"]


class ScopeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q")
        self.rules = {}
        for key in [*AUTHORIZED, "extra", "implicit"]:
            boundary = f"Tool/upstream/{key}"
            self.rules[key] = {"target_dir": boundary, "allowed_boundary": boundary}
            if key != "implicit":
                self.rules[key]["ci_enabled"] = key in AUTHORIZED
        self.save_rules()
        self.write(INSIDE, "inside")
        self.write(OUTSIDE, "outside")
        self.write(CACHE, "{}")
        self.git("add", "--", RULES, INSIDE, OUTSIDE, CACHE)
        self.git(
            "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "fixture",
        )

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def save_rules(self):
        self.write(RULES, json.dumps({"upstreams": self.rules}))

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env)

    def guard(self, action, target=TARGET, *, reject=False, messages=(), data=b""):
        result = subprocess.run(
            [sys.executable, "-B", str(GUARD), action, "--", target],
            cwd=self.root, env=self.env, capture_output=True, input=data,
        )
        self.assertEqual(result.returncode, 1 if reject else 0, result.stderr)
        for message in messages:
            self.assertIn(message.encode(), result.stderr)
        if reject:
            self.assertIn(b"upstream scope check failed", result.stderr)
            self.assertEqual(result.stdout, b"")
        return result.stdout.decode().strip()

    def test_explicit_opt_in_and_skip_messages(self):
        skipped = ("Skipping extra: ci_enabled=false", "Skipping implicit: ci_enabled=missing")
        selected = self.guard("targets", "all", messages=skipped)
        self.assertEqual(selected.splitlines(), AUTHORIZED)
        self.assertEqual(self.guard("targets"), TARGET)
        for target in ("", "extra", "implicit", "unknown", "--help", "../" + TARGET, TARGET + "\n"):
            with self.subTest(target=target):
                self.guard("targets", target, reject=True)
        self.guard("stage", "all", reject=True)

    def test_only_boolean_switches_are_accepted(self):
        for invalid in (1, 0, None, "false", "true", [], {}):
            with self.subTest(invalid=invalid):
                self.rules["extra"]["ci_enabled"] = invalid
                self.save_rules()
                self.guard("targets", "all", reject=True)

    def test_missing_flags_do_not_authorize_any_source(self):
        for rule in self.rules.values():
            rule.pop("ci_enabled", None)
        self.save_rules()
        self.guard("targets", "all", reject=True)
        self.guard("targets", reject=True)

    def test_invalid_manifest_fails_before_listing_any_target(self):
        for boundary in ("", ".", "Tool/upstream", ROOT + "/..", "/" + ROOT, ROOT + "-copy"):
            with self.subTest(boundary=boundary):
                self.rules[TARGET] = dict(target_dir=boundary, allowed_boundary=boundary, ci_enabled=True)
                self.save_rules()
                self.guard("targets", "all", reject=True)
        self.rules[TARGET] = dict(target_dir="elsewhere", allowed_boundary=ROOT, ci_enabled=True)
        self.save_rules()
        self.guard("targets", reject=True)
        del self.rules[TARGET]
        self.save_rules()
        self.guard("targets", reject=True)
        self.write(RULES, '{"upstreams":{},"upstreams":{}}')
        self.guard("targets", reject=True)

    def test_clean_and_empty_index(self):
        self.guard("clean")
        self.guard("stage")
        self.assertEqual(self.guard("staged"), "empty")
        self.write(INSIDE, "pre-existing")
        self.guard("clean", reject=True)
        self.git("add", "--", INSIDE)
        self.guard("clean", reject=True)
        self.guard("stage", reject=True)

    def test_modifications_new_files_and_cache(self):
        new = f"{ROOT}/新 子目录/[a] 资料.txt"
        self.write(new, "new")
        self.write(INSIDE, "modified")
        self.write(CACHE, '{"test":1}')
        self.guard("stage")
        self.assertEqual(self.guard("staged"), "ready")
        names = self.git("diff", "--cached", "--name-only", "-z").decode().split("\0")
        self.assertCountEqual(names, [new, INSIDE, CACHE, ""])

    def test_deleted_last_file_and_updated_cache(self):
        (self.root / INSIDE).unlink()
        (self.root / ROOT).rmdir()
        self.write(CACHE, '{"changed":true}')
        self.guard("stage")
        self.assertEqual(self.guard("staged"), "ready")
        self.assertEqual(self.git("diff", "--cached", "--diff-filter=D", "--name-only", "-z"),
                         INSIDE.encode() + b"\0")

    def test_failed_git_command_is_not_an_empty_index(self):
        self.env["GIT_INDEX_FILE"] = str(self.root / OUTSIDE)
        self.guard("staged", reject=True)

    def test_move_within_boundary(self):
        dest = f"{ROOT}/新 名字.txt"
        (self.root / INSIDE).rename(self.root / dest)
        self.guard("stage")
        self.assertEqual(self.guard("staged"), "ready")
        self.assertEqual(self.git("diff", "--cached", "--name-status", "-z", "-M"),
                         f"R100\0{INSIDE}\0{dest}\0".encode())

    def test_reject_outside_before_any_staging(self):
        self.write(INSIDE, "new")
        for outside in (OUTSIDE, ROOT + "-copy/a", CACHE + ".bak", "Tool/upstream/fixture-a/a"):
            with self.subTest(outside=outside):
                self.write(outside, "unrelated")
                self.guard("stage", reject=True)
                self.assertEqual(self.git("diff", "--cached", "--name-only", "-z"), b"")
                if outside == OUTSIDE:
                    self.write(outside, "outside")
                else:
                    (self.root / outside).unlink()

    def test_rename_from_outside(self):
        self.git("mv", "--", OUTSIDE, f"{ROOT}/移入 文件.txt")
        self.guard("stage", reject=True)
        self.guard("staged", reject=True)

    def test_rename_to_outside(self):
        self.git("mv", "--", INSIDE, "移出 文件.txt")
        self.guard("stage", reject=True)
        self.guard("staged", reject=True)

    def test_late_untracked_and_staged_changes(self):
        self.write(INSIDE, "change")
        self.guard("stage")
        self.write("late file", "untracked")
        self.guard("staged", reject=True)
        self.git("add", "--", "late file")
        self.guard("staged", reject=True)

    def test_hard_link_blocks_staging(self):
        os.link(self.root / OUTSIDE, self.root / ROOT / "other")
        self.guard("stage", reject=True, messages=("standalone regular file",))

    def test_directory_link_blocks_preflight(self):
        link = self.root / ROOT / "linked"
        if os.name == "nt":
            subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(self.root / "setup")],
                cwd=self.root, env=self.env, check=True, stdout=subprocess.PIPE,
            )
        else:
            link.symlink_to(self.root / "setup", target_is_directory=True)
        self.guard("clean", reject=True, messages=("link or reparse point",))

    def test_cache_must_advance_only_selected_target(self):
        revision = b"a" * 10
        self.guard("verify-cache", reject=True, data=revision)
        for data, reject in (
            ({TARGET: "abc"}, True),
            ({TARGET: "b" * 40}, True),
            ({TARGET: "a" * 40, "other": "b" * 40}, True),
            ({TARGET: "a" * 40}, False),
        ):
            with self.subTest(data=data):
                self.write(CACHE, json.dumps(data))
                self.git("add", "--", CACHE)
                self.guard("verify-cache", reject=reject, data=revision)

    def test_late_edit_to_staged_file(self):
        self.write(INSIDE, "first")
        self.guard("stage")
        self.write(INSIDE, "second")
        self.guard("staged", reject=True)


class RecordTests(unittest.TestCase):
    def test_link_and_reparse_point_types(self):
        for mode, attributes in ((stat.S_IFLNK, 0), (stat.S_IFREG, stat.FILE_ATTRIBUTE_REPARSE_POINT),
                                 (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            info = SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_nlink=1)
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                validate_entry("fixture", info)

    def test_ambiguous_update_exit_requires_positive_evidence(self):
        revision = "    [..] 远程最新 SHA: 123456789a\n"
        conclusion = "  [*] 检查结论: 上游仓库有新版本发布，可运行同步指令合并。\n"
        self.assertEqual(confirm_update(revision + conclusion), "123456789a")
        for report in ("", conclusion, revision * 2 + conclusion, revision + "error", "lookup failed\n" + conclusion):
            with self.subTest(report=report), self.assertRaises(ValueError):
                confirm_update(report)

    def test_both_paths_are_preserved(self):
        for kind in (b"R", b"C"):
            paths = (b"a b\n", b"c\td")
            data = b"\0".join((*paths, b""))
            self.assertEqual(list(records(kind + b"  " + data, cached=False)),
                             [(kind + b" ", paths)])
            self.assertEqual(list(records(kind + b"087\0" + data, cached=True)),
                             [(kind + b"087", paths)])

    def test_unknown_conflicted_and_truncated(self):
        for data in (b"UU a\0", b"!! a\0", b"XY a\0", b" M\ta\0", b"?? a", b"R  a\0", b"?? \0"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                list(records(data, cached=False))
        for data in (b"U\0a\0", b"X\0a\0", b"R101\0a\0b\0", b"C100\0a\0", b"M\0", b"A\0a"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                list(records(data, cached=True))


if __name__ == "__main__":
    unittest.main()
