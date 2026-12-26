"""Offline checks of the local fork. Installer tests use temporary fixtures; no live deployment."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = ('fork', 'config_parity')
GROUPS = {
    'files': ('install_receipt', 'uninstall_agent_dir', 'pi_agent_snapshot'),
    'config': ('mcp_merge', 'pi_config_preservation', 'optional_config'),
    'install': ('install_agent_dir', 'install_exit', 'kettu_python_preflight', 'dependency_integrity'),
    'update': ('update_dryrun_exit', 'verify_agent_dir'),
    'mirror': ('sync_upstream', 'upstream_scope'),
}
ALL = tuple(GROUPS)


def git(*args):
    env = dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='none')
    return subprocess.check_output(['git', '--no-optional-locks', *args], cwd=ROOT, env=env)


def selection(paths):
    groups = set()
    review = set()
    for path in paths:
        base = Path(path).name
        if path.startswith('Tool/') or base in ('probe-mcp.py', 'test_tool_inventory.py',
                                                 'test_tool_resolver_parity.py'):
            review.add('runtime_evidence_required')
        if path.startswith(('setup/sync-upstream.', 'setup/upstream-rules.',
                            'setup/check_upstream_scope.', 'setup/test_sync_upstream.',
                            'setup/test_upstream_scope.', '.github/workflows/upstream-sync.')):
            groups.add('mirror')
        elif path.startswith('fork/') or path in ('INSTALL-KETTU.md', 'setup/kettu-bot/README.md'):
            continue
        elif base in ('update.sh', 'update.ps1', 'test_update_dryrun_exit.py'):
            groups.update(('update', 'install', 'config'))
        elif base.startswith(('uninstall', 'test_uninstall')):
            groups.update(('files', 'config'))
        else:
            groups.update(ALL)  # Shared helpers, unclassified paths and renamed endpoints.
    return [*BASE, *(name for key in ALL if key in groups for name in GROUPS[key])], sorted(review)


def command(name):
    if name == 'fork':
        return ['-m', 'unittest', 'discover', '-s', 'fork/tests']
    if name == 'pi_agent_snapshot':
        return ['-m', 'unittest', 'discover', '-s', 'setup', '-p', 'test_pi_agent_snapshot.py']
    return ['setup/test_' + name + '.py']


def evaluate(name, timeout=240):
    # Count only the summary written by unittest; empty discovery is not a pass.
    try:
        result = subprocess.run([sys.executable, '-IB', *command(name)], cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return dict(suite=name, status='timeout')
    output = result.stdout.decode('utf-8', errors='replace')
    counts = re.findall(r'^Ran (\d+) tests? in ', output, re.M)
    count = int(counts[0]) if len(counts) == 1 else 0
    skipped = sum(map(int, re.findall(r'skipped=(\d+)', output)))
    status = 'passed'
    if result.returncode or not count or not re.search(r'^OK(?: \(.*\))?\s*\Z', output, re.M):
        status = 'failed'
    elif skipped or '[SKIP]' in output:
        status = 'skipped'
    return dict(suite=name, status=status, ran=count, skipped=skipped, code=result.returncode)


def source():
    problems = []
    tracked = set(git('ls-files', '-z').decode('utf-8').split('\0'))
    # Source verification requires no generated profile, installed copy or home directory.
    required = {'fork/changes.json', 'fork/check.py', 'setup/upstream-rules.json',
                'INSTALL-KETTU.md', 'setup/kettu-bot/README.md'}
    required.update('setup/test_' + name + '.py' for name in selection(['*'])[0] if name != 'fork')
    for path in sorted(required):
        if path not in tracked or not (ROOT / path).is_file():
            problems.append('missing:' + path)
    for path in sorted(tracked):
        if path.startswith(('fork/', 'setup/')) and path.endswith('.py'):
            try:
                ast.parse((ROOT / path).read_text('utf-8-sig'), filename=path)
            except (SyntaxError, UnicodeError, OSError):
                problems.append('invalid:' + path)
    if (not problems and (ROOT / 'INSTALL-KETTU.md').read_bytes()
            != (ROOT / 'setup/kettu-bot/README.md').read_bytes()):
        problems.append('documentation_differs')
    template = 'Tool/mcp/mcp.json.template'
    if template not in tracked or not (ROOT / template).is_file():
        problems.append('default_bash_template_unavailable')
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--since', help='full local ancestor commit; otherwise run every listed suite')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--source-only', action='store_true')
    args = parser.parse_args()
    head = git('rev-parse', 'HEAD').decode().strip()
    changed = ['*']
    if args.since:
        if not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', args.since):
            parser.error('expected a full pinned commit')
        try:
            git('merge-base', '--is-ancestor', args.since, head)
        except subprocess.CalledProcessError:
            parser.error('expected an available local ancestor of HEAD')
        changed = git('diff', '--no-renames', '--name-only', '-z', args.since, head,
                      '--').decode('utf-8').split('\0')[:-1]
    suites, review = selection(changed)
    tree = git('status', '--porcelain', '-z')
    report = dict(commit=head, since=args.since, system=platform.system(),
                  python=platform.python_version(), dirty=bool(tree),
                  deployment='not_tested', host='not_tested', review=review)
    if args.plan:
        print(json.dumps(dict(report, suites=suites), indent=2))
        return 0
    report['source_issues'] = source()
    if not args.source_only:
        with ThreadPoolExecutor(max_workers=3) as pool:
            report['offline'] = list(pool.map(evaluate, suites))
    incomplete = any(row['status'] != 'passed' for row in report.get('offline', []))
    report['state_changed'] = tree != git('status', '--porcelain', '-z') or head != git('rev-parse', 'HEAD').decode().strip()
    print(json.dumps(report, indent=2))
    if incomplete or report['state_changed']:
        return 1
    return 2 if tree or review or report['source_issues'] else 0


if __name__ == '__main__':
    sys.exit(main())
