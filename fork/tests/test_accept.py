"""Offline selection and reporting must not turn absent evidence into success."""
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch

ACCEPT = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'accept.py'))


class Acceptance(unittest.TestCase):
    def test_scope_and_unknown_changes(self):
        select = ACCEPT['selection']
        basic, review = select([])
        self.assertIn('fork', basic)
        self.assertFalse(review)
        mirror, _ = select(['setup/upstream-rules.json'])
        self.assertTrue(set(basic) < set(mirror))
        self.assertIn('upstream_scope', mirror)
        self.assertNotIn('uninstall_agent_dir', mirror)
        suites, review = select(['setup/test_tool_inventory.py', 'setup/update.ps1'])
        self.assertIn('runtime_evidence_required', review)
        self.assertIn('update_dryrun_exit', suites)
        self.assertIn('mcp_merge', suites)
        self.assertEqual(len(suites), len(set(suites)))

    def test_empty_discovery_failure_skip_and_timeout(self):
        run = ACCEPT['evaluate']
        ok = b'Ran 2 tests in 0.10s\n\nOK\n'
        with patch.object(subprocess, 'run') as stub:
            for code, output, status in ((0, ok, 'passed'), (1, ok, 'failed'),
                                        (0, b'Ran 0 tests in 0s\nOK\n', 'failed'),
                                        (0, b'[SKIP] missing shell\n' + ok, 'skipped'),
                                        (0, ok.rstrip() + b' (skipped=1)\n', 'skipped')):
                stub.return_value = subprocess.CompletedProcess([], code, stdout=output)
                self.assertEqual(run('fork')['status'], status)
            stub.side_effect = subprocess.TimeoutExpired('fixture', 1)
            self.assertEqual(run('fork')['status'], 'timeout')
