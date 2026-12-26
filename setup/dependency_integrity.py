"""Verify offline ZIP contents and fill only missing files, without running packages."""

import argparse
import hashlib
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


def manifest(archive, target):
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
        valid = any(re.fullmatch(r'(?:@[^/]+/)?[^/.@][^/]*/package\.json', name) for name in populated)
    if not valid:
        raise ValueError(f'missing or empty {target} markers')
    return files


def stage_package(root, archive_path, destination, stage):
    check_parents(root, destination)
    if inspect(archive_path) is None:
        raise FileNotFoundError(archive_path)
    pending = []
    with ZipFile(archive_path) as archive:
        for name, entry in manifest(archive, destination.name).items():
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
