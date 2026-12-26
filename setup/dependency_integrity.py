"""Verify offline ZIP contents and fill only missing files, without running packages."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile
from zipfile import ZipFile


NODE_PACKAGES = (
    ('js-reverse-mcp', 'node_modules.zip', 'node_modules'),
    ('playwright-mcp', 'node_modules.zip', 'node_modules'),
)
PACKAGES = NODE_PACKAGES + (('ida-pro-mcp', 'venv.zip', '.venv'),)


def inspect(path, *, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f'link or reparse point: {path}')
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f'expected directory: {path}')
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f'expected independent regular file: {path}')
    return info


def check_parents(root, path):
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if inspect(current, directory=True) is None:
            break


def member_parts(entry):
    name = entry.orig_filename.replace('\\', '/')
    parts = name.removesuffix('/').split('/')
    for part in parts:
        if (not part or part.endswith((' ', '.')) or PureWindowsPath(part).is_reserved()
                or re.search(r'[\x00-\x1f<>:"|?*]', part)):
            raise ValueError(f'unsafe ZIP path: {name!r}')
    kind = stat.S_IFMT(entry.external_attr >> 16)
    directory = name.endswith('/')
    if (kind not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
            or entry.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (directory and entry.file_size)):
        raise ValueError(f'invalid ZIP member: {name!r}')
    return parts, directory


def read_object(raw, label):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError(f'duplicate key: {label}')
        return obj

    obj = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError(f'invalid object: {label}')
    return obj


def pinned_versions(lock):
    # Compare actual versions, not ranges. npm v1 records top-level dependencies
    # by name; v2/v3 use paths, including nested packages and an empty root key.
    modern = 'packages' in lock
    entries = lock.get('packages' if modern else 'dependencies')
    if not isinstance(entries, dict):
        raise ValueError('invalid lock manifest')
    versions = {}
    for key, item in entries.items():
        if modern and not key.startswith('node_modules/'):
            continue
        if not isinstance(item, dict) or item.get('link'):
            raise ValueError(f'invalid or linked lock entry: {key}')
        version = item.get('version')
        if not isinstance(version, str) or not version:
            raise ValueError(f'missing lock version: {key}')
        versions[key.removeprefix('node_modules/')] = dict(
            version=version, optional=item.get('optional') is True,
            dev=item.get('dev') is True and item.get('optional') is not True)
    return versions


def verify_metadata(archive, files, lock):
    # Validate all present package roots, including scoped and nested packages.
    actual = {}
    for path, entry in files.items():
        if not re.fullmatch(r'(?:(?:@[^/]+/)?[^/.@][^/]*/node_modules/)*(?:@[^/]+/)?[^/.@][^/]*/package\.json', path):
            continue
        pkg = read_object(archive.read(entry), path)
        version = pkg.get('version')
        if (not isinstance(pkg.get('name'), str) or not pkg['name'].strip()
                or not isinstance(version, str)
                or not re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}'
                                    r'(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?', version, re.ASCII)):
            raise ValueError(f'invalid package metadata: {path}')
        actual[path.removesuffix('/package.json')] = version
    if not any('/node_modules/' not in key for key in actual):
        raise ValueError('missing node_modules metadata')
    locks = [lock] if lock is not None else []
    if '.package-lock.json' in files:
        locks.append(read_object(archive.read(files['.package-lock.json']), '.package-lock.json'))
    for data in locks:
        for name, pinned in pinned_versions(data).items():
            # 仅开发或可选依赖允许缺省：离线归档按运行时依赖打包，这类包
            # 可能整目录不带根 package.json（如 chrome-devtools-frontend 的
            # Chromium 源码树）。一旦存在就仍按锁定版本核对。
            if (pinned['optional'] or pinned['dev']) and name not in actual:
                continue
            if actual.get(name) != pinned['version']:
                raise ValueError(f'missing package or lock mismatch: {name}')


def manifest(archive, target, lock=None):
    # A ZIP contains either the directory itself or its contents, never both.
    members = [(entry, *member_parts(entry)) for entry in archive.infolist()]
    roots = {parts[0] for _, parts, _ in members}
    wrappers = {'.venv', 'venv'} if target == '.venv' else {target}
    wrapped = bool(roots & wrappers)
    if wrapped and len(roots) != 1:
        raise ValueError('mixed ZIP roots')
    names = set()
    directories = set()
    files = {}
    for entry, parts, directory in members:
        if wrapped:
            parts = parts[1:]
        if not parts and directory:
            continue
        if not parts or parts[0].casefold() in wrappers:
            raise ValueError(f'invalid ZIP nesting: {entry.filename}')
        name = '/'.join(parts)
        key = name.casefold()
        if key in names:
            raise ValueError(f'duplicate ZIP path: {name}')
        names.add(key)
        directories.update('/'.join(parts[:i]).casefold() for i in range(1, len(parts)))
        if not directory:
            files[name] = entry
    if any(name.casefold() in directories for name in files):
        raise ValueError('conflicting ZIP file and directory paths')

    populated = {name for name, entry in files.items() if entry.file_size}
    if target == '.venv':
        valid = {'pyvenv.cfg', 'Scripts/python.exe'} <= populated
    else:
        verify_metadata(archive, files, lock)
        return files
    if not valid:
        raise ValueError(f'missing or empty {target} markers')
    return files


def stage_package(root, archive_path, destination, stage):
    check_parents(root, destination)
    if inspect(archive_path) is None:
        raise FileNotFoundError(archive_path)
    pending = []
    lock = None
    lock_path = archive_path.parent / 'package-lock.json'
    if destination.name == 'node_modules' and inspect(lock_path) is not None:
        lock = read_object(lock_path.read_bytes(), lock_path)
    with ZipFile(archive_path) as archive:
        for name, entry in manifest(archive, destination.name, lock).items():
            path = destination / name
            check_parents(destination, path.parent)
            existing = inspect(path)
            with archive.open(entry) as source:
                if existing is not None:
                    with path.open('rb') as local:
                        digest = hashlib.file_digest(local, 'sha256').digest()
                    if existing.st_size != entry.file_size or digest != hashlib.file_digest(source, 'sha256').digest():
                        raise ValueError(f'file conflict, preserved: {path}')
                    continue
                # Read to EOF for ZIP CRC verification before publishing any file.
                staged = stage / name
                staged.parent.mkdir(parents=True, exist_ok=True)
                with staged.open('xb') as output:
                    shutil.copyfileobj(source, output)
                if staged.stat().st_size != entry.file_size:
                    raise ValueError(f'truncated ZIP member: {name}')
                pending.append((staged, path))
    return pending


def restore(root, packages):
    safe = root / 'Tool/mcp/Tool/safe'
    check_parents(root, safe)
    pending = []
    with tempfile.TemporaryDirectory(prefix='.deps-', dir=safe) as temp:
        for module, filename, target in packages:
            folder = safe / module
            archive = folder / filename
            try:
                pending.extend(stage_package(root, archive, folder / target, Path(temp) / module))
            except Exception as exc:
                raise ValueError(f'{archive}: {exc}') from exc

        # Never replace existing files. Interrupted publication can resume on retry.
        for staged, path in pending:
            check_parents(root, path.parent)
            path.parent.mkdir(parents=True, exist_ok=True)
            if os.name == 'nt':
                staged.rename(path)  # Windows rename fails if the destination exists.
            else:
                os.link(staged, path)
                staged.unlink()
    return len(pending)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node-only', action='store_true', help='check and restore only the two Node ZIPs')
    args = parser.parse_args()
    try:
        count = restore(Path(__file__).absolute().parents[1], NODE_PACKAGES if args.node_only else PACKAGES)
    except Exception as error:
        print(f'Offline dependency check failed: {error}', file=sys.stderr)
        sys.exit(1)
    print(f'OK {count}')
