#!/usr/bin/env python3
"""Read-only fork accounting over pinned committed Git trees (stdlib only)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

LEDGER = 'fork/changes.json'
COMPARED, INPUT_ERROR, INVENTORY_ONLY, REVIEW = 0, 2, 10, 20


class InputError(ValueError):
    pass


class Git:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.env = dict(os.environ, GIT_OPTIONAL_LOCKS='0',
                        GIT_NO_LAZY_FETCH='1', GIT_NO_REPLACE_OBJECTS='1',
                        GIT_ALLOW_PROTOCOL='')
        self.root = Path(self.run('rev-parse', '--show-toplevel').decode().strip())
        if self.run('rev-parse', '--is-shallow-repository').strip() != b'false':
            raise InputError('shallow history cannot establish introduction/ancestry')

    def run(self, *args, allowed=(0,)):
        proc = subprocess.run(
            ['git', '--no-optional-locks', '--literal-pathspecs',
             '-c', 'core.fsmonitor=false', '-C', str(self.root), *args],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        if proc.returncode not in allowed:
            raise InputError(proc.stderr.decode('utf-8', 'replace').strip() or
                             'git command failed: ' + args[0])
        return proc.stdout

    def commit(self, ref):
        if not nonblank(ref) or ref.startswith('-'):
            raise InputError('expected a commit reference')
        return self.run('rev-parse', '--verify', '--end-of-options',
                        ref + '^{commit}').decode().strip()

    def ancestor(self, older, newer):
        return self.run('merge-base', older, newer, allowed=(0, 1)).decode().strip() == older

    def tree(self, commit):
        result = {}
        for record in self.run('ls-tree', '-rz', '--full-tree', commit).split(b'\0'):
            if record:
                meta, path = record.split(b'\t', 1)
                result[path.decode('utf-8', 'surrogateescape')] = meta.decode().split()
        return result

    def diff(self, older, newer):
        words = self.run('diff', '--no-ext-diff', '--no-textconv',
                         '--name-status', '-z', '--find-renames',
                         older, newer, '--').split(b'\0')
        rows, index = [], 0
        while index < len(words) and words[index]:
            status = words[index].decode('ascii')
            count = 2 if status[0] in 'RC' else 1
            paths = [p.decode('utf-8', 'surrogateescape')
                     for p in words[index + 1:index + count + 1]]
            if len(paths) != count:
                raise InputError('incomplete git -z diff record')
            rows.append({'status': status, 'paths': paths})
            index += count + 1
        return rows

    def snapshot(self):
        return (self.commit('HEAD'),
                self.run('status', '--porcelain=v1', '-z', '--untracked-files=all'))


def exact_path(value):
    if (not isinstance(value, str) or not value or
        any(c in value for c in '\\:*?[]') or
        any(ord(c) < 32 for c in value) or
        value.startswith(('/', '-')) or
        any(p in ('', '.', '..', '.git') for p in value.split('/')) or
        str(PurePosixPath(value)) != value):
        raise InputError('expected exact repository path: ' + repr(value))
    return value


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def validate_entry(entry, ids, owners):
    if not isinstance(entry, dict):
        raise InputError('entry must be an object')
    eid = entry.get('id')
    if not nonblank(eid) or not re.fullmatch(r'[A-Z0-9][A-Z0-9-]*', eid) or eid in ids:
        raise InputError('invalid or duplicate stable ID')
    ids.add(eid)
    for key in ('purpose', 'owner', 'remove_when'):
        if not nonblank(entry.get(key)):
            raise InputError(eid + ': missing ' + key)
    paths = entry.get('paths')
    if not isinstance(paths, list) or not paths:
        raise InputError(eid + ': missing exact paths')
    for path in paths:
        exact_path(path)
        if path in owners:
            raise InputError('duplicate path: ' + path)
        owners[path] = eid
    tests = entry.get('acceptance')
    if not isinstance(tests, list) or not tests or not all(map(nonblank, tests)):
        raise InputError(eid + ': missing acceptance tests')
    intro = entry.get('introduction')
    if not isinstance(intro, dict) or intro.get('method') not in ('first-add', 'first-change'):
        raise InputError(eid + ': invalid introduction method')
    expected = intro.get('expected_commit')
    if expected is not None and (not isinstance(expected, str) or
                                 not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', expected)):
        raise InputError(eid + ': expected_commit must be a full hash')
    deps = entry.get('upstream_dependencies')
    if not isinstance(deps, list):
        raise InputError(eid + ': dependencies must be an explicit list')
    for dep in deps:
        if not isinstance(dep, dict) or dep.get('kind') not in ('file', 'tree'):
            raise InputError(eid + ': dependency kind must be file/tree')
        exact_path(dep.get('path'))
        if not nonblank(dep.get('trigger')):
            raise InputError(eid + ': dependency trigger required')


def read_ledger(git, tree):
    meta = tree.get(LEDGER)
    if not meta or meta[0] not in ('100644', '100755'):
        raise InputError('F must contain a regular committed ' + LEDGER)
    try:
        data = json.loads(git.run('cat-file', 'blob', meta[2]).decode('utf-8'))
    except (ValueError, UnicodeError) as exc:
        raise InputError('invalid committed ledger: ' + str(exc)) from exc
    if not isinstance(data, dict) or data.get('schema_version') != 1:
        raise InputError('unsupported ledger schema')
    if not isinstance(data.get('entries'), list) or not data['entries']:
        raise InputError('entries must be a nonempty list')
    ids, owners = set(), {}
    for entry in data['entries']:
        validate_entry(entry, ids, owners)
    if LEDGER not in owners:
        raise InputError('ledger must register its own exact path')
    return data, owners


def endpoints(rows):
    return {path for row in rows for path in row['paths']}


def introduction(git, base, local, path, method):
    args = ['log', '--reverse', '--format=%H', '--no-renames']
    if method == 'first-add':
        args += ['--diff-filter=A']
    lines = git.run(*args, base + '..' + local, '--', path).decode().splitlines()
    if not lines:
        raise InputError('no introduction found after B: ' + path)
    return lines[0]


def decorate(rows, owners):
    return [dict(row, owners={p: owners.get(p) for p in row['paths']}) for row in rows]


def inspect(args):
    git = Git(args.repo)
    before = git.snapshot()
    local = git.commit(args.local)
    local_tree = git.tree(local)
    ledger, owners = read_ledger(git, local_tree)
    if not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', str(ledger.get('base'))):
        raise InputError('ledger base must be a full commit hash')
    base = git.commit(ledger['base'])
    if not git.ancestor(base, local):
        raise InputError('B must be an ancestor of F')
    upstream = git.commit(args.upstream) if args.upstream is not None else None
    result = git.commit(args.result) if args.result is not None else None
    if result and not upstream:
        raise InputError('--result requires explicit --upstream')
    if upstream and not git.ancestor(base, upstream):
        raise InputError('B must be an ancestor of U')
    if result and not all(git.ancestor(c, result) for c in (local, upstream)):
        raise InputError('R must contain both F and U')
    accepted = ledger.get('last_accepted_upstream')
    if accepted is not None:
        accepted = git.commit(accepted)
        if not git.ancestor(base, accepted) or not git.ancestor(accepted, local):
            raise InputError('accepted upstream must descend from B and be contained in F')
    lf = git.diff(base, local)
    lp = endpoints(lf)
    report = {'B': base, 'F': local, 'U': upstream, 'R': result,
              'last_accepted_upstream': accepted, 'phase': 'post' if result else 'pre',
              'local_changes': decorate(lf, owners), 'introductions': {},
              'unregistered': sorted(lp - owners.keys()), 'same_name': [],
              'dependency_impacts': [], 'unknown': [], 'missing_registered': [],
              'remaining': [], 'unexpected_loss': [], 'retirement_candidates': [],
              'dirty': bool(before[1]), 'state_changed': False,
              'limitations': ['No functional tests executed by this checker.',
                              'Human review required for overlap and dependencies.']}
    for entry in ledger['entries']:
        origins = {}
        for path in entry['paths']:
            origins[path] = introduction(git, base, local, path,
                                        entry['introduction']['method'])
            expected = entry['introduction'].get('expected_commit')
            if expected and origins[path] != expected:
                raise InputError('introduction mismatch: ' + path)
            if path not in local_tree and path not in lp:
                report['missing_registered'].append(path)
        report['introductions'][entry['id']] = origins

    report['upstream_changes'] = []
    if upstream:
        changes = git.diff(base, upstream)
        report['upstream_changes'] = decorate(changes, owners)
        touched = endpoints(changes)
        overlap = touched & (lp | owners.keys())
        report['same_name'] = sorted(overlap)
        classified = set(overlap)
        for entry in ledger['entries']:
            for dep in entry['upstream_dependencies']:
                root = dep['path']
                matches = sorted(p for p in touched if p == root or (
                    dep['kind'] == 'tree' and p.startswith(root + '/')))
                if matches:
                    classified.update(matches)
                    report['dependency_impacts'].append(
                        dict(dep, id=entry['id'], affected=matches))
        report['unknown'] = sorted(touched - classified)
    else:
        report['phase'] = 'inventory'

    if result:
        remaining = git.diff(upstream, result)
        report['remaining'] = decorate(remaining, owners)
        residual = endpoints(remaining)
        report['unregistered'] = sorted((lp | residual) - owners.keys())
        utree = git.tree(upstream)
        rtree = git.tree(result)
        for path in sorted(lp):
            original = local_tree.get(path)
            if rtree.get(path) != original:
                report['unexpected_loss'].append(path)
            elif utree.get(path) == original:
                report['retirement_candidates'].append(path)

    after = git.snapshot()
    report['dirty'] |= bool(after[1])
    report['state_changed'] = before != after
    reasons = ('dirty', 'state_changed', 'unregistered', 'missing_registered',
               'same_name', 'dependency_impacts', 'unknown', 'unexpected_loss',
               'retirement_candidates')
    report['review'] = [key for key in reasons if report[key]]
    if report['review']:
        return REVIEW, dict(report, status='review')
    if not upstream:
        return INVENTORY_ONLY, dict(report, status='inventory_only')
    return COMPARED, dict(report, status='compared')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--repo', default='.')
    parser.add_argument('--local', required=True, help='F, pinned before integration')
    parser.add_argument('--upstream', help='U, explicit upstream target')
    parser.add_argument('--result', help='R, integration result containing F and U')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        code, report = inspect(args)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        code, report = INPUT_ERROR, {'status': 'input_error', 'error': str(exc)}
    report['exit_code'] = code
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(report['status'], '(exit', str(code) + ')')
        for key, value in report.items():
            if key not in ('status', 'exit_code'):
                print(key, '=', json.dumps(value, ensure_ascii=False))
    return code


if __name__ == '__main__':
    sys.exit(main())
