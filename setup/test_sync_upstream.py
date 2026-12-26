#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Seep Reverse Lab — 上游定点隔离同步与防外溢机制单元测试
"""

import contextlib
import io
import json
import tempfile
from pathlib import Path
from unittest import mock
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import importlib.util

spec = importlib.util.spec_from_file_location(
    "sync_upstream",
    os.path.join(os.path.dirname(__file__), "sync-upstream.py")
)
sync_upstream_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_upstream_mod)

SpilloverSecurityViolation = sync_upstream_mod.SpilloverSecurityViolation
assert_within_boundary = sync_upstream_mod.assert_within_boundary
load_rules = sync_upstream_mod.load_rules
matches_any_pattern = sync_upstream_mod.matches_any_pattern


class TestSyncUpstreamBoundary(unittest.TestCase):
    def setUp(self):
        self.root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

    def test_within_boundary_allowed(self):
        # 正常同目录写入
        boundary = "Tool/upstream/apk-reverse"
        valid_file = "Tool/upstream/apk-reverse/src/main.py"
        # 应该正常通过，不抛出异常
        try:
            assert_within_boundary(valid_file, boundary, self.root_dir)
        except SpilloverSecurityViolation:
            self.fail("assert_within_boundary raised SpilloverSecurityViolation unexpectedly!")

    def test_spillover_to_sibling_blocked(self):
        # 试图从 A 溢出写入到 B 目录
        boundary = "Tool/upstream/apk-reverse"
        sibling_file = "Tool/upstream/open-tgtylab/hacked.txt"
        with self.assertRaises(SpilloverSecurityViolation):
            assert_within_boundary(sibling_file, boundary, self.root_dir)

    def test_spillover_path_traversal_blocked(self):
        # 试图通过 ../ 跨越目录
        boundary = "Tool/upstream/apk-reverse"
        traversal_file = "Tool/upstream/apk-reverse/../../cases/evil.py"
        with self.assertRaises(SpilloverSecurityViolation):
            assert_within_boundary(traversal_file, boundary, self.root_dir)

    def test_spillover_to_root_blocked(self):
        # 试图写入根目录文件
        boundary = "Tool/upstream/apk-reverse"
        root_file = "README.md"
        with self.assertRaises(SpilloverSecurityViolation):
            assert_within_boundary(root_file, boundary, self.root_dir)

    def test_pattern_matching(self):
        excludes = [".git/**", ".github/**", "**/node_modules/**", "**/*.pyc"]
        self.assertTrue(matches_any_pattern(".git/config", excludes))
        self.assertTrue(matches_any_pattern(".github/workflows/ci.yml", excludes))
        self.assertTrue(matches_any_pattern("lib/node_modules/pkg/index.js", excludes))
        self.assertTrue(matches_any_pattern("src/__pycache__/foo.cpython-311.pyc", excludes))
        self.assertFalse(matches_any_pattern("src/main.py", excludes))

    def test_rules_manifest_integrity(self):
        rules_path = os.path.join(os.path.dirname(__file__), "upstream-rules.json")
        rules = load_rules(rules_path)
        self.assertIn("upstreams", rules)
        for key, conf in rules["upstreams"].items():
            self.assertIn("repo", conf)
            self.assertIn("target_dir", conf)
            self.assertIn("allowed_boundary", conf)
            self.assertEqual(conf["target_dir"], conf["allowed_boundary"],
                             f"Target dir and boundary should match for sandboxing in {key}")


class TestReceipt(unittest.TestCase):
    """Only synthetic data. Replace both remote queries and the repository copy."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = 'demo'
        self.dest = self.root / 'Tool/upstream/demo'
        self.rule = dict(repo='fixture', branch='main', target_dir='Tool/upstream/demo',
                         allowed_boundary='Tool/upstream/demo', preserve_local=['personal.txt'])
        self.remote = self.actual = 'a' * 40
        self.source = {'中文 name.txt': b'one'}
        self.cache = {'other': 'previous'}
        self.call = sync_upstream_mod.sync_single_upstream
        self.enterContext(mock.patch.object(sync_upstream_mod, 'get_remote_head_sha',
                                            side_effect=lambda *_: self.remote))
        self.enterContext(mock.patch.object(sync_upstream_mod.subprocess, 'check_output',
                                            side_effect=lambda *a, **kw: self.actual))
        self.clone = self.enterContext(mock.patch.object(sync_upstream_mod.subprocess, 'run',
                                                         side_effect=self.fake_copy))
        self.enterContext(mock.patch.object(sync_upstream_mod, 'detect_proxy', return_value=None))
        self.enterContext(mock.patch.object(sync_upstream_mod, 'get_root_dir', return_value=str(self.root)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def fake_copy(self, cmd, **kwargs):
        self.assertIn('clone', cmd)
        for path, data in self.source.items():
            (Path(cmd[-1]) / path).write_bytes(data)
        return mock.Mock(returncode=0)

    def status(self, **options):
        return self.call(self.key, self.rule, str(self.root), sha_cache=self.cache, **options)[1]

    def test_unavailable_unverified_and_dry_run(self):
        self.remote = None
        self.assertEqual(self.status(check_only=True), 'UNKNOWN')
        self.remote = self.actual
        self.cache[self.key] = self.remote
        self.assertEqual(self.status(check_only=True), 'UNVERIFIED_LEGACY')
        self.clone.assert_not_called()
        self.assertEqual(self.status(dry_run=True), 'PREVIEW')
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.cache[self.key], self.remote)

    def test_files_rule_drift_and_preserved_user_edits(self):
        self.dest.mkdir(parents=True)
        personal = self.dest / 'personal.txt'
        personal.write_bytes(b'private')
        self.source[personal.name] = b'new'
        self.assertEqual(self.status(), 'SYNC_SUCCESS')
        self.assertEqual(personal.read_bytes(), b'private')
        self.assertEqual(self.status(check_only=True), 'UP_TO_DATE')
        self.rule['branch'] = 'other'
        self.assertEqual(self.status(), 'REVIEW_RULES')
        self.rule['branch'] = 'main'
        (self.dest / '中文 name.txt').write_bytes(b'my change')
        self.assertEqual(self.status(check_only=True), 'REVIEW_LOCAL_CHANGES')
        self.assertEqual(self.status(), 'REVIEW_LOCAL_CHANGES')
        self.assertEqual(self.clone.call_count, 1)

    def test_branch_moves_before_copy_and_rename_retry(self):
        self.status()
        self.remote = 'b' * 40
        self.source = {'new.txt': b'one'}
        before = self.cache[self.key]
        self.assertEqual(self.status(), 'SOURCE_CHANGED')
        self.assertEqual(before, self.cache[self.key])
        self.assertFalse((self.dest / 'new.txt').exists())
        self.actual = self.remote
        self.assertEqual(self.status(), 'SYNC_SUCCESS')
        receipt = self.cache[self.key]
        self.assertEqual(receipt['commit'], self.actual)
        self.assertEqual(receipt['added'], ['new.txt'])
        self.assertEqual(receipt['retired_kept'], ['中文 name.txt'])
        self.assertEqual((self.dest / '中文 name.txt').read_bytes(), b'one')
        self.assertEqual(self.cache['other'], 'previous')

    def test_unowned_and_duplicate_cache_do_not_get_replaced(self):
        self.dest.mkdir(parents=True)
        path = self.dest / '中文 name.txt'
        path.write_bytes(b'mine')
        self.assertEqual(self.status(), 'UNOWNED_CONFLICT')
        self.assertEqual(path.read_bytes(), b'mine')
        self.assertNotIn(self.key, self.cache)
        cache = self.root / 'receipt.json'
        cache.write_text('{"duplicate":1,"duplicate":2}', encoding='utf8')
        with self.assertRaises(ValueError):
            sync_upstream_mod.load_sha_cache(cache)

    def test_cli_status_and_no_cache_write_on_failure(self):
        setup = self.root / 'setup'
        setup.mkdir()
        path = setup / '.upstream-shas.json'
        path.write_bytes(b'{"other":"old"}')
        rules = {'upstreams': {self.key: self.rule}}
        (setup / 'upstream-rules.json').write_text(json.dumps(rules), encoding='utf8')
        def invoke(*args):
            try:
                with mock.patch.object(sys, 'argv', ['check', *args]):
                    sync_upstream_mod.main()
            except SystemExit as exc:
                return exc.code
            return 0
        self.remote = None
        self.assertEqual(invoke('--check-only'), 3)
        self.remote = self.actual
        self.assertEqual(invoke('--check-only'), 2)
        self.clone.side_effect = None
        self.clone.return_value = mock.Mock(returncode=1, stderr='fixture failure')
        self.assertEqual(invoke(), 1)
        self.assertEqual(path.read_bytes(), b'{"other":"old"}')
        self.clone.side_effect = self.fake_copy
        self.assertEqual(invoke(), 0)
        self.assertEqual(invoke('--check-only'), 0)
        self.assertEqual(json.loads(path.read_bytes())['other'], 'old')


if __name__ == "__main__":
    unittest.main()
