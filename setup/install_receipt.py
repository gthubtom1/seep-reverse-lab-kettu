"""Protect ordinary files during a local installation. No tools or packages are run here."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import sys
import tempfile
import uuid


RECEIPT = '.seep-install-receipt.json'
JOURNAL = '.seep-recovery.json'
STATE_FILES = {'shared-skills-manifest.json', 'install-summary.json', 'kettu-mcp-add.json', 'kettu-next-steps.md'}
RESERVED = {'auth.json', 'models.json', 'settings.json', 'mcp.json', 'tools.json', 'system.md'}
DIR = {'kind': 'dir'}


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON key')
    return result


def canonical(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def check_name(name):
    if not isinstance(name, str) or any(ch in name for ch in '\\:\x00\r\n'):
        raise ValueError('unsafe receipt path')
    for part in name.split('/'):
        if not part or part.endswith((' ', '.')) or Path(part).is_reserved():
            raise ValueError('unsafe receipt path')


def inspect(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f'link or reparse point: {path}')
    if stat.S_ISDIR(info.st_mode):
        return DIR
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f'not an independent regular file: {path}')
    return fingerprint(path.read_bytes())


def fingerprint(data):
    if data is None or data == DIR:
        return data
    return {'kind': 'file', 'sha': hashlib.sha256(data).hexdigest(), 'size': len(data)}


def directory(path):
    path = Path(os.path.abspath(path))
    if path == path.parent:
        raise ValueError('root directory is not a valid installation target')
    for parent in (*reversed(path.parents), path):
        if inspect(parent) not in (None, DIR):
            raise ValueError(f'not a directory: {parent}')
    return path


def disjoint(*paths):
    seen = []
    for path in paths:
        path = Path(canonical(path))
        if any(path == p or path in p.parents or p in path.parents for p in seen):
            raise ValueError(f'overlapping directories: {path}')
        seen.append(path)


def valid_entry(row):
    return row == DIR or (
        isinstance(row, dict) and set(row) == {'kind', 'sha', 'size'} and row['kind'] == 'file'
        and isinstance(row['sha'], str) and re.fullmatch('[0-9a-f]{64}', row['sha'])
        and type(row['size']) is int and row['size'] >= 0)


def owned_name(scope, name, row):
    check_name(name)
    top, sep, child = name.partition('/')
    if top.startswith('.') or top.casefold() in RESERVED or top.casefold().startswith('backup-'):
        return False
    if scope == 'shared' or top in ('skills', 'extensions'):
        return bool(sep) or row == DIR
    if name == 'seep-inventory':
        return row == DIR
    return name in ('AGENTS.md', 'seep-system.md', 'seep-inventory/tool_inventory.py') and row != DIR


def config_receipt(doc, scope):
    # A v1 receipt claims only ordinary files. Never adopt existing settings on upgrade.
    fields = {'schema_version', 'scope', 'root', 'entries'}
    if doc.get('schema_version') == 1 and set(doc) == fields:
        return {}
    groups = doc.get('config')
    if (doc.get('schema_version') != 2 or scope != 'pi' or set(doc) != fields | {'config'}
            or not isinstance(groups, dict) or not groups or groups.keys() - {'mcpServers', 'packages'}):
        raise ValueError('invalid configuration receipt')
    for hashes in groups.values():
        if (not isinstance(hashes, list) or not hashes
                or not all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) for h in hashes)
                or len(hashes) != len(set(hashes))):
            raise ValueError('invalid configuration fingerprints')
    return groups


def read_receipt(root, scope):
    path = root / RECEIPT
    if inspect(path) is None:
        return {}, {}
    return parse_receipt(path, root, scope)


def parse_receipt(path, root, scope):
    doc = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)
    if (not isinstance(doc, dict) or type(doc.get('schema_version')) is not int
            or doc.get('scope') != scope or doc.get('root') != canonical(root)
            or not isinstance(doc.get('entries'), dict)):
        raise ValueError(f'invalid receipt or root: {path}')
    groups = config_receipt(doc, scope)
    names = set()
    for name, row in doc['entries'].items():
        if (not owned_name(scope, name, row) or name.casefold() in names
                or not valid_entry(row)):
            raise ValueError(f'invalid receipt entry: {name}')
        names.add(name.casefold())
    for name in doc['entries']:
        for parent in Path(name).parents:
            if doc['entries'].get(parent.as_posix(), DIR) != DIR:
                raise ValueError(f'not a directory in receipt: {parent}')
    return doc['entries'], groups


def walk(source):
    """Yield relative files and empty directories without following links."""
    if inspect(source) != DIR:
        raise ValueError(f'missing source directory: {source}')
    for item in sorted(source.iterdir()):
        row = inspect(item)
        if row == DIR:
            yield item.name, DIR
            for name, value in walk(item):
                yield item.name + '/' + name, value
        elif row is not None:
            yield item.name, item
        else:
            raise ValueError(f'source disappeared: {item}')


def expect(path, before):
    directory(path.parent)
    if inspect(path) != before:
        raise ValueError(f'file changed during installation: {path}')


@contextmanager
def locked(root):
    # OS releases the lock even if the installer process terminates abruptly.
    directory(root)
    if os.name == 'nt':
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY
        handle = os.open(root / '.seep-install.lock', flags, 0o600)
    else:
        import fcntl
        handle = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if os.name != 'nt':
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(handle)


def replace(path, before, value, expected=None):
    """Compare again after staging. Never replace a newly arrived file on create."""
    if value is None:
        expect(path, before)
        if before == DIR:
            path.rmdir()
        else:
            path.unlink()
        return
    if value == DIR:
        expect(path, None)
        path.mkdir()
        return
    directory(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        if isinstance(value, Path):
            shutil.copy2(value, temp)
        else:
            temp.write_bytes(value)
        if expected is not None:
            expect(temp, expected)
        expect(path, before)
        if before is None:
            os.link(temp, path)
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def restore(root, backup, rows, *, apply=True):
    """Check every old copy and later edit before changing any file. Safe to retry."""
    pending = []
    removing = set()
    for name, change in reversed(list(rows.items())):
        check_name(name)
        if not isinstance(change, dict) or set(change) != {'before', 'after'}:
            raise ValueError('invalid recovery record')
        old, new = change['before'], change['after']
        if old == new or any(v is not None and not valid_entry(v) for v in (old, new)):
            raise ValueError('invalid recovery fingerprints')
        path = root / name
        directory(path.parent)
        value = old
        if old not in (None, DIR):
            value = backup / name
            expect(value, old)
        if inspect(path) == old:
            continue
        expect(path, new)
        if old is None:
            if new == DIR and any(child not in removing for child in path.iterdir()):
                raise ValueError(f'new directory contains subsequent user files: {path}')
            removing.add(path)
        pending.append((name, new, value, old))
    for name, new, value, old in pending:
        if apply:
            replace(root / name, new, value, old)
        else:
            print(name)


def recover(args):
    root, backup = directory(args.agent), directory(args.backup)
    if backup.parent == root:
        if not re.fullmatch(r'backup-(pi|kettu-bot|uninstall)-[0-9a-f]{12}', backup.name):
            raise ValueError('invalid in-place backup directory')
    else:
        if args.scope == 'pi':
            raise ValueError('Pi backup must be directly under the selected agent directory')
        disjoint(root, backup)
    journal = backup / JOURNAL
    if inspect(journal) in (DIR, None):
        raise ValueError('missing recovery journal')
    doc = json.loads(journal.read_bytes(), object_pairs_hook=unique)
    if not isinstance(doc, dict) or doc.pop('checksum', None) != fingerprint(encode(doc))['sha']:
        raise ValueError('damaged recovery journal')
    if (not isinstance(doc, dict) or set(doc) != {'version', 'root', 'scope', 'backup', 'changes'}
            or type(doc['version']) is not int or doc['version'] != 1 or doc['root'] != canonical(root)
            or doc['backup'] != canonical(backup) or doc['scope'] != args.scope
            or not isinstance(doc['changes'], dict) or not doc['changes']):
        raise ValueError('invalid recovery journal, scope or target')
    rows = doc['changes']
    if len({name.casefold() for name in rows}) != len(rows):
        raise ValueError('duplicate recovery destination')
    for name, row in rows.items():
        check_name(name)
        if not isinstance(row, dict) or set(row) != {'before', 'after'}:
            raise ValueError('invalid recovery row')
        if args.scope == 'state':
            allowed = name in STATE_FILES and DIR not in row.values()
        elif name == RECEIPT:
            allowed = DIR not in row.values() and row['after'] is not None
            if row['before'] is not None:
                expect(backup / name, row['before'])
                parse_receipt(backup / name, root, args.scope)
        elif args.scope == 'pi' and name in ('mcp.json', 'settings.json'):
            allowed = (backup.name.startswith(('backup-pi-', 'backup-uninstall-')) or
                       (name == 'mcp.json' and backup.name.startswith('backup-kettu-bot-')))
            allowed = allowed and DIR not in row.values() and row['after'] is not None
        else:
            allowed = RECEIPT in rows and all(owned_name(args.scope, name, item)
                                             for item in row.values() if item is not None)
        if not allowed:
            raise ValueError(f'outside recovery scope: {name}')
    if args.apply:
        with locked(root):
            restore(root, backup, rows)
    else:
        restore(root, backup, rows, apply=False)


def make_parents(folder, created):
    directory(folder)
    for parent in (*reversed(folder.parents), folder):
        if not parent.exists():
            parent.mkdir()
            created.append(parent)
    directory(folder)


class Batch:
    """Plan several roots together. Prepare every backup before the first replacement."""
    def __init__(self):
        self.changes = {}
        self.backups = {}
        self.inputs = {}
        self.scopes = {}

    def add_root(self, root, backup, scope='pi'):
        root = directory(root)
        backup = directory(backup)
        for other, saved in self.backups.items():
            disjoint(root, other)
            disjoint(backup, saved)
            disjoint(root, saved)
            disjoint(backup, other)
        if backup == root or backup in root.parents or backup.exists():
            raise ValueError(f'unsafe or existing backup: {backup}')
        self.scopes[root] = scope
        self.backups[root] = backup
        self.changes[root] = {}
        return root

    def put(self, root, name, value, before):
        check_name(name)
        path = root / name
        expect(path, before)
        if path in self.inputs:
            raise ValueError(f'duplicate destination: {path}')
        self.inputs[path] = before
        after = inspect(value) if isinstance(value, Path) else fingerprint(value)
        if before != after:
            self.changes[root][name] = (value, {'before': before, 'after': after})
        return after

    def managed(self, root, scope, sources, refresh=lambda name: True, configure=None):
        previous = inspect(root / RECEIPT)
        entries, groups = read_receipt(root, scope)
        names = {key.casefold(): key for key in entries}
        active = set()
        for name, value in sources:
            if (not owned_name(scope, name, value) or name in active
                    or names.setdefault(name.casefold(), name) != name):
                raise ValueError(f'ambiguous or reserved destination: {name}')
            active.add(name)
            path = root / name
            directory(path.parent)
            old = inspect(path)
            if old is not None and name not in entries:
                # Matching legacy files are tolerated but never silently adopted.
                if (old == DIR and value == DIR) or (isinstance(value, Path) and old == inspect(value)):
                    self.inputs[path] = old
                    continue
                raise ValueError(f'unmanaged file conflict: {path}')
            if name in entries and old != entries[name]:
                raise ValueError(f'managed file edited or missing: {path}')
            if old is not None and (value == DIR) != (old == DIR):
                raise ValueError(f'file type changed: {path}')
            entries[name] = self.put(root, name, value, old)
        # A partial installer may only retire files in the components it supplied.
        self.retire(root, entries, lambda key: key not in active and refresh(key))
        if configure:
            configure(groups)
        self.receipt(root, scope, entries, previous, groups)

    def retire(self, root, entries, selected):
        removed = set()
        for name in sorted(entries, key=lambda key: key.count('/'), reverse=True):
            if not selected(name):
                continue
            path = root / name
            directory(path.parent)
            if inspect(path) != entries[name]:
                continue
            if entries[name] == DIR and any(child not in removed for child in path.iterdir()):
                continue
            self.put(root, name, None, entries.pop(name))
            removed.add(path)

    def receipt(self, root, scope, entries, previous, groups):
        doc = {'schema_version': 1, 'root': canonical(root), 'scope': scope, 'entries': entries}
        if groups:
            doc.update(schema_version=2, config=groups)
        self.put(root, RECEIPT, encode(doc), previous)

    def add_config(self, root, path, old, new, groups, parser):
        # Record only actual additions, never a whole JSON file, user settings or secrets.
        field = 'mcpServers' if path.name == 'mcp.json' else 'packages'
        empty = {} if field == 'mcpServers' else []
        before = parser(old.decode('utf-8-sig')).get(field, empty) if old is not None else empty
        after = parser(new.decode('utf-8'))[field]
        if field == 'mcpServers':
            additions = [(key, value) for key, value in after.items() if key not in before]
        else:
            if after[:len(before)] != before:
                raise ValueError('unexpected changes to existing packages')
            additions = after[len(before):]
        if additions:
            groups[field] = sorted(set(groups.get(field, [])) | {item_hash(field, v) for v in additions})
        self.put(root, path.name, new, fingerprint(old))

    def prepare(self, root, items, created):
        backup = self.backups[root]
        make_parents(backup.parent, created)
        backup.mkdir(mode=0o700)
        created.append(backup)
        rows = {}
        for name, (value, change) in items.items():
            rows[name] = change
            if change['before'] not in (None, DIR):
                saved = backup / name
                make_parents(saved.parent, created)
                shutil.copy2(root / name, saved)
                expect(saved, change['before'])
            if isinstance(value, Path):
                expect(value, change['after'])
        journal = {'version': 1, 'root': canonical(root), 'scope': self.scopes[root],
                   'backup': canonical(backup), 'changes': rows}
        journal['checksum'] = fingerprint(encode(journal))['sha']
        # Preserve operation order for child-first rollback of newly created trees.
        with (backup / JOURNAL).open('x', encoding='utf-8') as stream:
            json.dump(journal, stream)
            stream.flush()
            os.fsync(stream.fileno())

    def commit(self):
        created, undo = [], {}
        with ExitStack() as locks:
            try:
                for root in sorted(self.backups):
                    if self.changes[root]:
                        make_parents(root, created)
                        locks.enter_context(locked(root))
                for path, row in self.inputs.items():
                    expect(path, row)
                for root, items in self.changes.items():
                    if items:
                        self.prepare(root, items, created)
                for root, items in self.changes.items():
                    undo[root] = {}
                    for name, (value, change) in items.items():
                        path = root / name
                        replace(path, change['before'], value, change['after'])
                        undo[root][name] = change
                        expect(path, change['after'])
            except BaseException as error:
                problems = []
                for root, rows in reversed(list(undo.items())):
                    try:
                        restore(root, self.backups[root], rows)
                    except (OSError, ValueError) as exc:
                        problems.append(f'{self.backups[root]}: {exc}')
                if problems:
                    raise RuntimeError('manual recovery required: ' + '; '.join(problems)) from error
                # Keep any backup containing originals. Drop only our metadata-only journals.
                for root, backup in self.backups.items():
                    if backup in created and all(row['before'] in (None, DIR)
                                                 for _, row in self.changes[root].values()):
                        (backup / JOURNAL).unlink(missing_ok=True)
                locks.close()
                for folder in reversed(created):
                    try:
                        folder.rmdir()
                    except OSError:
                        pass
                raise


def shared_items(source):
    """Retain the existing flat layout without replacing an entire user directory."""
    if inspect(source) != DIR:
        raise ValueError('missing shared source')
    folders = []
    for item in sorted(source.iterdir()):
        if item.name == 'update' or inspect(item) != DIR:
            continue
        if item.name == 'safe-skills':
            folders.extend(p for p in sorted(item.iterdir()) if inspect(p) == DIR)
        else:
            folders.append(item)
    if len({p.name.casefold() for p in folders}) != len(folders):
        raise ValueError('duplicate shared directory after flattening')
    for folder in folders:
        yield folder.name, DIR
        for name, value in walk(folder):
            yield folder.name + '/' + name, value


def add_shared(batch, source, target, manifest, backup):
    source = directory(source)
    disjoint(source, target, manifest.parent, backup)
    target = batch.add_root(target, backup, 'shared')
    files = list(shared_items(source))
    names = [name for name, _ in files if '/' not in name]
    old, _ = read_receipt(target, 'shared')
    for name in names:
        if inspect(target / name) is not None and name not in old:
            raise ValueError(f'unmanaged shared directory: {name}')
    batch.managed(target, 'shared', files)
    replaced = {name.split('/')[0] for name, (_, row) in batch.changes[target].items()
                if name != RECEIPT and row['before'] is not None}
    return {'schema': 1, 'source': str(source), 'target': str(target),
            'managed_directories': names, 'backup_directory': str(backup) if replaced else None,
            'backed_up_directories': sorted(replaced), 'receipt': str(target / RECEIPT)}


def install_shared(source, target, manifest, backup_root):
    manifest = Path(os.path.abspath(manifest))
    tag = uuid.uuid4().hex
    batch = Batch()
    backup_root = directory(backup_root)
    batch.add_root(manifest.parent, backup_root / ('manifest-' + tag), 'state')
    result = add_shared(batch, source, target, manifest, backup_root / tag)
    batch.put(manifest.parent, manifest.name, encode(result), inspect(manifest))
    batch.commit()
    return result


def item_hash(field, value):
    return hashlib.sha256(encode([field, value])).hexdigest()


def remove_config(batch, root, groups, args):
    if not groups:
        return []
    config = runpy.run_path(str(Path(__file__).with_name('mcp-merge.py')))
    preview = []
    for field, name, keep in [('mcpServers', 'mcp.json', args.keep_mcp),
                              ('packages', 'settings.json', args.keep_packages)]:
        if keep or field not in groups:
            continue
        path = root / name
        previous = inspect(path)
        # An uninstall relinquishes all selected claims, even if the user edited
        # or removed an item. A later identical user addition must stay theirs.
        claimed = groups.pop(field)
        if previous is None:
            preview.append(f'{RECEIPT}: release {field} ({len(claimed)})')
            continue
        raw = config['read_target'](path)
        if raw is None or fingerprint(raw) != previous:
            raise ValueError(f'configuration changed: {name}')
        if field == 'mcpServers':
            doc = config['parse_config'](raw.decode('utf-8-sig'))
            values = list(doc.get(field, {}).items())
        else:
            doc = config['parse_object'](raw.decode('utf-8-sig'))
            config['merge_packages'](doc, [])  # validate without adding packages
            values = doc.get(field, [])
        if any(k != field and k.casefold() == field.casefold() for k in doc):
            raise ValueError(f'ambiguous configuration: {name}')
        hashes = [item_hash(field, v) for v in values]
        # A duplicate could be a manually added copy. Leave both untouched.
        counts = Counter(hashes)
        remove = {h for h in claimed if counts[h] == 1}
        if len(remove) != len(claimed):
            preview.append(f'{RECEIPT}: release {field} ({len(claimed) - len(remove)})')
        if not remove:
            continue
        kept = [v for v, h in zip(values, hashes) if h not in remove]
        doc[field] = dict(kept) if field == 'mcpServers' else kept
        batch.put(root, name, encode(doc), previous)
        for i, (value, h) in enumerate(zip(values, hashes)):
            if h in remove:
                label = json.dumps(value[0], ensure_ascii=True) if field == 'mcpServers' else str(i)
                preview.append(f'{name}: {field}[{label}]')
    return preview


def install_config(args):
    root = directory(args.agent)
    previous = inspect(root / RECEIPT)
    entries, groups = read_receipt(root, 'pi')
    batch = Batch()
    batch.add_root(root, root / ('backup-pi-' + uuid.uuid4().hex[:12]))
    plan_config(batch, root, groups)
    if batch.changes[root]:
        batch.receipt(root, 'pi', entries, previous, groups)
        batch.commit()


def plan_config(batch, root, groups, source=None, interpreter=None, template_path=None):
    config = runpy.run_path(str(Path(__file__).with_name('mcp-merge.py')))
    if interpreter is None:
        defaults = config['parse_config'](sys.stdin.buffer.read().decode('utf-8-sig'), template=True)
        baseline = os.environ.get('SEEP_MCP_BASELINE')
        previous = None
        if baseline and Path(baseline).is_file():
            previous = config['load_template'](baseline, {})
        for path, old, data in config['plan_pi_files'](root, defaults, previous=previous):
            batch.add_config(root, path, old, data, groups, config['parse_object'])
        return
    # The Bash route manages only the entries selected by the original CLI.
    ida = os.environ.get('SEEP_IDA_ROOT')
    subs = {'<SEEP_ROOT>': source.parent.as_posix(), '<SEEP_PYTHON>': interpreter.replace('\\', '/')}
    if ida:
        subs['<IDA_ROOT>'] = Path(os.path.abspath(ida)).as_posix()
        subs['<IDA_PYTHON>'] = subs['<IDA_ROOT>'] + '/python311/python.exe'
    template = config['load_template'](str(template_path or source / 'mcp/mcp.json.template'), subs)
    old = config['read_target'](root / 'mcp.json')
    current = config['parse_config'](old.decode('utf-8-sig')) if old is not None else {}
    merged, _ = config['merge'](current, template, ida)
    if merged is not current:
        batch.add_config(root, root / 'mcp.json', old, encode(merged), groups, config['parse_object'])


def install_staged(args):
    stage = directory(args.stage)
    agent = directory(args.agent)
    state = directory(args.state)
    roots = [stage, agent, state]
    if args.shared:
        roots.extend([directory(args.shared), directory(args.source)])
    disjoint(*roots)
    batch = Batch()
    tag = uuid.uuid4().hex[:12]
    batch.add_root(agent, agent / ('backup-kettu-bot-' + tag))
    batch.managed(agent, 'pi', walk(stage / 'pi'),
                  lambda name: name.startswith('extensions/'),
                  configure=lambda groups: plan_config(batch, agent, groups))
    if args.shared:
        manifest = state / 'state/shared-skills-manifest.json'
        result = add_shared(batch, args.source, args.shared, manifest, state / 'backups/shared-skills' / tag)
        directory(stage / 'state')
        with (stage / 'state' / manifest.name).open('xb') as output:
            output.write(encode(result))
    batch.add_root(state / 'state', state / 'backups/state' / tag, 'state')
    for name, value in walk(stage / 'state'):
        if name not in STATE_FILES or value == DIR:
            raise ValueError(f'unexpected state file: {name}')
        batch.put(state / 'state', name, value, inspect(state / 'state' / name))
    batch.commit()


def pi_items(source):
    skills = source / 'skill'
    if inspect(skills) == DIR:
        yield 'skills', DIR
        for name, value in shared_items(skills):
            yield 'skills/' + name, value
    prompts = source / 'prompts'
    if inspect(prompts) != DIR:
        return
    for name, target in [('SYSTEM.md', 'seep-system.md'), ('AGENTS.md', 'AGENTS.md')]:
        if inspect(prompts / name) is not None:
            yield target, prompts / name
    extensions = prompts / 'extensions'
    if inspect(extensions) == DIR:
        yield 'extensions', DIR
        for path in sorted(extensions.glob('*.ts')):
            if inspect(path) != DIR:
                yield 'extensions/' + path.name, path


def install_pi(args):
    root = directory(args.agent)
    source = directory(args.source)
    disjoint(root, source)
    batch = Batch()
    batch.add_root(root, root / ('backup-pi-' + uuid.uuid4().hex[:12]))
    skills = inspect(source / 'skill') == DIR
    extensions = inspect(source / 'prompts') == DIR and inspect(source / 'prompts/extensions') == DIR
    def configure(groups):
        if args.defaults or args.template_python:
            plan_config(batch, root, groups, source, args.template_python, getattr(args, 'template', None))

    batch.managed(root, 'pi', pi_items(source), lambda name:
                  (skills and name.startswith('skills/')) or
                  (extensions and name.startswith('extensions/') and name.count('/') == 1 and name.endswith('.ts')),
                  configure=configure)
    if not args.check:
        batch.commit()


def remove_owned(args):
    root = directory(args.agent)
    receipt = inspect(root / RECEIPT)
    if not receipt:
        raise ValueError('missing installation receipt')
    entries, groups = read_receipt(root, args.scope)
    batch = Batch()
    batch.add_root(root, root / ('backup-uninstall-' + uuid.uuid4().hex[:12]), args.scope)

    def selected(name):
        if args.scope == 'shared' or name.split('/')[0] == 'skills':
            return not args.keep_skills
        return not args.keep_prompts

    batch.retire(root, entries, selected)
    files = list(batch.changes[root])
    preview = files + remove_config(batch, root, groups, args)
    if preview:
        for item in preview:
            print(item)
        if args.apply:
            batch.receipt(root, args.scope, entries, receipt, groups)
            batch.commit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    pi = commands.add_parser('pi')
    pi.add_argument('--agent', required=True, type=Path)
    pi.add_argument('--source', required=True, type=Path)
    pi.add_argument('--check', action='store_true')
    config = pi.add_mutually_exclusive_group()
    config.add_argument('--defaults', action='store_true')
    config.add_argument('--template-python')
    pi.add_argument('--template', type=Path)
    update = commands.add_parser('config')
    update.add_argument('--agent', required=True, type=Path)
    remove = commands.add_parser('remove')
    remove.add_argument('--agent', required=True, type=Path)
    remove.add_argument('--scope', choices=['pi', 'shared'], default='pi')
    remove.add_argument('--keep-skills', action='store_true')
    remove.add_argument('--keep-prompts', action='store_true')
    remove.add_argument('--keep-mcp', action='store_true')
    remove.add_argument('--keep-packages', action='store_true')
    remove.add_argument('--apply', action='store_true')
    recovery = commands.add_parser('recover')
    recovery.add_argument('--agent', required=True, type=Path)
    recovery.add_argument('--backup', required=True, type=Path)
    recovery.add_argument('--scope', choices=['pi', 'shared', 'state'], default='pi')
    recovery.add_argument('--apply', action='store_true')
    staged = commands.add_parser('staged')
    staged.add_argument('--agent', required=True, type=Path)
    staged.add_argument('--stage', required=True, type=Path)
    staged.add_argument('--state', required=True, type=Path)
    staged.add_argument('--shared', type=Path)
    staged.add_argument('--source', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'recover':
            recover(args)
            return 0
        if args.command == 'remove':
            remove_owned(args)
            return 0
        if args.command == 'config':
            install_config(args)
        elif args.command == 'pi':
            install_pi(args)
        else:
            if bool(args.shared) != bool(args.source):
                parser.error('--shared and --source must be supplied together')
            install_staged(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'[ERROR] {exc}', file=sys.stderr)
        return 1
    print('OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
