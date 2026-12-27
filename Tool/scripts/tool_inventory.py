"""Discover local software and record explicit, path-specific version checks."""

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


WINDOWS = os.name == "nt"
SCHEMA_VERSION = 1
SAMPLE_LIMIT = 25
EVIDENCE_FIELDS = {"status", "kind", "program", "args", "exit_code", "checked_at", "summary", "reason", "sha256"}
WINDOWS_CANDIDATES = {".exe", ".com", ".bat", ".cmd", ".ps1"}
PROBES = {
    "ffmpeg": ("-version", r"ffmpeg version \S+.*"),
    "ffprobe": ("-version", r"ffprobe version \S+.*"),
    "node": ("--version", r"v\d+\.\d+\.\d+(?:[-+]\S+)?"),
    "python": ("--version", r"Python \d+\.\d+\.\d+\S*"),
}


class InventoryError(ValueError):
    pass


class LinkSkipped(OSError):
    pass


class FileChanged(OSError):
    pass


class HelpRequested(Exception):
    pass


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise InventoryError(message)

    def print_help(self, file=None):
        raise HelpRequested(self.format_help())


def absolute(value):
    if not value or "\0" in value:
        raise InventoryError("expected a nonempty filesystem path")
    path = Path(os.path.abspath(os.path.expanduser(value)))
    if WINDOWS and (
        path.drive.startswith(("\\\\.\\", "\\\\?\\"))
        or any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:])
    ):
        raise InventoryError(f"expected a standard Windows filesystem path: {value}")
    return path


def key(path):
    return os.path.normcase(os.fspath(path))


def timestamp(ns):
    return datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat().replace("+00:00", "Z")


def issue(errors, kind, path, message):
    errors.append({"kind": kind, "path": str(path) if path is not None else None, "message": str(message)[:600]})


def ordinary(info):
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise LinkSkipped("symbolic link or reparse point skipped")
    return info


def scoped_stat(path, root):
    """Inspect components at and below root. The caller selects the root's ancestors."""
    relative = path.relative_to(root)
    info = ordinary(root.lstat())
    current = root
    for part in relative.parts:
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "expected a directory", str(current))
        current /= part
        info = ordinary(current.lstat())
    return info


def file_id(info):
    return info.st_dev, info.st_ino


def fingerprint(info):
    return [*file_id(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode]


@contextmanager
def open_regular(path, root, flags=os.O_RDONLY):
    try:
        before = scoped_stat(path, root)
        if not stat.S_ISREG(before.st_mode):
            raise InventoryError(f"expected a regular file: {path}")
    except FileNotFoundError:
        if not flags & os.O_CREAT:
            raise
        before = None
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        opened = os.fstat(descriptor)
        current = scoped_stat(path, root)
        if (not stat.S_ISREG(opened.st_mode) or file_id(opened) != file_id(current)
                or (before is not None and file_id(opened) != file_id(before))):
            raise FileChanged(f"file changed while opening: {path}")
        yield descriptor
    finally:
        os.close(descriptor)


def name(path):
    return path.stem if WINDOWS or path.suffix.lower() == ".jar" else path.name


def probe_rule(path):
    if WINDOWS and path.suffix.lower() != ".exe":
        return None
    label = path.stem.lower() if WINDOWS else path.name
    return PROBES.get("python" if re.fullmatch(r"python3(?:\.\d+)?", label) else label)


def direct_invocation(path, kind="cli"):
    return {"kind": kind, "program": str(path), "args": []}


def matches_direct(invocation, path):
    return (isinstance(invocation, dict) and invocation.get("kind") == "cli"
            and invocation.get("args") == [] and key(invocation["program"]) == key(path))


def invocation_agrees(saved, expected):
    if expected is None:
        return saved is None
    return isinstance(saved, dict) and all(saved.get(field) == value for field, value in expected.items())


def executable(path, info):
    if not stat.S_ISREG(info.st_mode):
        return False
    if WINDOWS:
        return path.suffix.lower() in WINDOWS_CANDIDATES
    return bool(info.st_mode & 0o111) and not re.search(
        r"(?:\.so(?:\..+)?|\.dylib|\.dll|\.jar|\.a)$", path.name, re.IGNORECASE
    )


def jar_invocation(path, root):
    try:
        with open_regular(path, root) as fd, open(fd, "rb", closefd=False) as source:
            with zipfile.ZipFile(source) as archive, archive.open("META-INF/MANIFEST.MF") as manifest:
                contents = manifest.read(65537)
    except (KeyError, EOFError, ValueError, zipfile.BadZipFile, zlib.error, RuntimeError):
        return None
    header = re.split(rb"\n\n", contents.replace(b"\r\n", b"\n").replace(b"\r", b"\n"), maxsplit=1)[0]
    if len(contents) <= 65536 and re.search(rb"^Main-Class: [^\s]", header, re.IGNORECASE | re.MULTILINE):
        return {"kind": "interpreter", "program": "java", "args": ["-jar", str(path)]}
    return None


def candidate(path, info, root):
    suffix = path.suffix.lower()
    if suffix == ".jar" and stat.S_ISREG(info.st_mode):
        invocation = jar_invocation(path, root)
        return invocation is not None, invocation
    if not executable(path, info):
        return False, None
    if probe_rule(path):
        return True, direct_invocation(path)
    if WINDOWS and suffix in {".bat", ".cmd"}:
        return True, direct_invocation(path, "batch")
    if WINDOWS and suffix == ".ps1":
        return True, {"kind": "script", "program": "powershell", "args": ["-File", str(path)]}
    if WINDOWS and suffix == ".com":
        return True, None
    return True, direct_invocation(path, "executable")


def discover(root, errors):
    files, blocked = {}, set()

    def skip(path, exc):
        blocked.add(path)
        issue(errors, "skipped_link" if isinstance(exc, LinkSkipped) else "traversal", path, exc)

    def walk(directory, parent_fd=None):
        fd = None
        try:
            before = scoped_stat(directory, root)
            if not stat.S_ISDIR(before.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "expected a directory", str(directory))
            if not WINDOWS:
                source = directory.name if parent_fd is not None else directory
                fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                if file_id(os.fstat(fd)) != file_id(before):
                    raise FileChanged("directory changed while opening")
            with os.scandir(directory if WINDOWS else fd) as entries:
                for entry in entries:
                    path = directory / entry.name
                    try:
                        # Windows DirEntry.stat omits device and inode IDs.
                        info = ordinary(path.lstat() if WINDOWS else os.stat(entry.name, dir_fd=fd, follow_symlinks=False))
                        if stat.S_ISDIR(info.st_mode):
                            walk(path, fd)
                        else:
                            found, invocation = candidate(path, info, root)
                            if found:
                                entry_key = key(path)
                                if entry_key in files:
                                    raise FileChanged("ambiguous filesystem path")
                                files[entry_key] = (path, fingerprint(info), invocation)
                    except (OSError, InventoryError) as exc:
                        skip(path, exc)
            if file_id(scoped_stat(directory, root)) != file_id(before):
                raise FileChanged("directory changed during traversal")
        except OSError as exc:
            skip(directory, exc)
        finally:
            if fd is not None:
                os.close(fd)

    walk(root)
    return files, blocked


def sha256(fd):
    digest = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while chunk := os.read(fd, 1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def ensure_current(path, root, identity):
    if fingerprint(scoped_stat(path, root)) != identity:
        raise FileChanged(f"file changed while checking: {path}")


def current_digest(path, root, identity):
    with open_regular(path, root) as fd:
        ensure_current(path, root, identity)
        digest = sha256(fd)
        ensure_current(path, root, identity)
        return digest


def probe(path, root, identity, started):
    argument, pattern = probe_rule(path)
    evidence = {"status": "failed", "kind": "version", "program": str(path), "args": [argument],
                "exit_code": None, "checked_at": timestamp(started)}
    with open_regular(path, root) as fd:
        ensure_current(path, root, identity)
        before = sha256(fd) if WINDOWS else None
        # Linux can execute the open descriptor, also for a shebang script.
        executable_path = f"/proc/self/fd/{fd}"
        options = ({"executable": executable_path, "pass_fds": (fd,)}
                   if sys.platform.startswith("linux") and os.path.exists(executable_path)
                   else {"executable": str(path)})
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith("PYTHON") and key.upper() not in {"NODE_OPTIONS", "BASH_ENV", "ENV"}}
        try:
            with tempfile.TemporaryFile() as output, tempfile.TemporaryDirectory() as cwd:
                result = subprocess.run([str(path), argument], shell=False, env=env, cwd=cwd,
                                        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                        timeout=5, **options)
                output.seek(0)
                sample = output.read(8193)
                if len(sample) > 8192:
                    # Only a whole version line can be evidence. The next byte may invalidate a prefix.
                    last_ending = max(sample.rfind(b"\n"), sample.rfind(b"\r"))
                    sample = sample[:last_ending + 1]
                lines = sample.decode("utf-8", errors="replace").splitlines()
            version = next((line.strip() for line in lines if re.fullmatch(pattern, line.strip())), None)
            evidence["exit_code"] = result.returncode
            if result.returncode == 0 and version:
                digest = sha256(fd)
                if before is not None and before != digest:
                    raise FileChanged("file content changed during the version check")
                evidence.update(status="verified", summary=version[:300], sha256=digest)
            else:
                evidence["reason"] = "nonzero_exit" if result.returncode else "unexpected_output"
                if lines:
                    evidence["summary"] = lines[0][:300]
        except FileChanged:
            raise
        except subprocess.TimeoutExpired:
            evidence["reason"] = "timeout"
        except OSError as exc:
            evidence.update(reason="launch_error", summary=str(exc)[:300])
        ensure_current(path, root, identity)
    return evidence


def json_bytes(document):
    return (json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8", "backslashreplace")


def unique_keys(items):
    result = {}
    for field, value in items:
        if field in result:
            raise InventoryError(f"duplicate JSON key: {field}")
        result[field] = value
    return result


def has_version_evidence(result, path):
    return (
        result.get("kind") == "version" and isinstance(result.get("program"), str)
        and key(result["program"]) == key(path)
        and type(result.get("exit_code")) is int and result["exit_code"] == 0
        and isinstance(result.get("args"), list) and bool(result["args"])
        and all(isinstance(arg, str) for arg in result["args"])
        and isinstance(result.get("checked_at"), str) and bool(result["checked_at"])
        and isinstance(result.get("summary"), str) and bool(result["summary"].strip())
        and isinstance(result.get("sha256"), str) and re.fullmatch(r"[0-9a-fA-F]{64}", result["sha256"]) is not None
    )


def validate(document):
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int:
        raise InventoryError("expected an inventory object with an integer schema_version")
    if document["schema_version"] != SCHEMA_VERSION:
        raise InventoryError(f"unsupported schema_version: {document['schema_version']}")
    if not isinstance(document.get("tools"), list):
        raise InventoryError("expected a tools array")
    paths = set()
    for row in document["tools"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise InventoryError("expected a tool object with a name")
        path = row.get("path")
        if not isinstance(path, str) or not os.path.isabs(path) or str(absolute(path)) != path or key(path) in paths:
            raise InventoryError(f"invalid or duplicate absolute tool path: {path!r}")
        paths.add(key(path))
        verification = row.get("verification")
        if row.get("presence") not in ("present", "missing") or not isinstance(verification, dict) or (
            verification.get("status") not in ("unverified", "verified", "failed")
        ):
            raise InventoryError(f"invalid presence or verification: {path}")
        if verification["status"] == "verified" and not has_version_evidence(verification, path):
            # Older or hand-edited rows remain discoverable. A list operation never writes this back.
            set_verification(row, {"status": "unverified", "reason": "incomplete_evidence"})
        invocation = row.get("invocation")
        if "invocation" not in row or (invocation is not None and not (
            isinstance(invocation, dict) and isinstance(invocation.get("kind"), str)
            and isinstance(invocation.get("program"), str) and isinstance(invocation.get("args"), list)
            and all(isinstance(arg, str) for arg in invocation["args"])
        )):
            raise InventoryError(f"invalid invocation: {path}")
        if any(type(row.get(field, 0)) is not int for field in ("observed_at_ns", "probe_started_at_ns")):
            raise InventoryError(f"invalid observation timestamp: {path}")
        for field in ("scan_root", "last_seen_at"):
            if field in row and not isinstance(row[field], str):
                raise InventoryError(f"invalid {field}: {path}")


def read_inventory(path):
    for attempt in range(3):
        try:
            with open_regular(path, path.parent) as fd, open(fd, "rb", closefd=False) as source:
                before = fingerprint(os.fstat(fd))
                raw = source.read()
                if fingerprint(os.fstat(fd)) != before:
                    raise FileChanged(f"inventory changed during read: {path}")
            break
        except FileNotFoundError:
            return {"schema_version": SCHEMA_VERSION, "tools": []}, None
        except FileChanged:
            if attempt == 2:
                raise
    try:
        document = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
        validate(document)
        # Reject non-JSON numeric constants, including in user-supplied fields.
        json.dumps(document, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise InventoryError(f"invalid inventory at {path}: {exc}") from exc
    return document, raw


@contextmanager
def locked(path):
    lock = path.with_name("tools.json.lock")
    with open_regular(lock, path.parent, os.O_RDWR | os.O_CREAT) as fd:
        deadline = time.monotonic() + 10
        while True:
            try:
                if WINDOWS:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        # Keep the sidecar in place. Closing the descriptor releases the lock.
        yield


def save(path, document, original):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tools.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(json_bytes(document))
            output.flush()
            os.fsync(output.fileno())
        deadline = time.monotonic() + 1
        while True:
            if read_inventory(path)[1] != original:
                raise FileChanged(f"inventory changed before replacement: {path}")
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if not WINDOWS or getattr(exc, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def set_verification(row, evidence):
    fields = {field: value for field, value in row.get("verification", {}).items() if field not in EVIDENCE_FIELDS}
    fields.update(evidence)
    row["verification"] = fields


def unverify(row):
    old = row.get("verification", {})
    if old.get("status") in ("verified", "failed"):
        row["previous_verification"] = old
    set_verification(row, {"status": "unverified"})
    row.pop("probe_started_at_ns", None)


def missing(row, started):
    unverify(row)
    row.update(presence="missing", observed_at_ns=started)


def observe(row, path, identity, invocation, started):
    matches = invocation_agrees(row.get("invocation"), invocation)
    if row.get("fingerprint") != identity or not matches:
        unverify(row)
    if not matches or "invocation" not in row:
        row["invocation"] = invocation
    row.setdefault("name", name(path))
    row.update(path=str(path), presence="present", last_seen_at=timestamp(started),
               observed_at_ns=started, fingerprint=identity)


def evidence_for(row, evidence, started):
    if evidence and row.get("probe_started_at_ns", 0) <= started:
        set_verification(row, evidence)
        row["probe_started_at_ns"] = started


def ordered(rows):
    return sorted(rows, key=lambda row: (row["name"].casefold(), key(row["path"])))


def scan(store, root, verify, response):
    started = time.time_ns()
    errors, counts = response["errors"], response["counts"]
    files, blocked = discover(root, errors)
    files = {entry_key: entry for entry_key, entry in files.items()
             if not any(parent in blocked for parent in (entry[0], *entry[0].parents))}
    counts.update(discovered=len(files), added=0, updated=0, marked_missing=0)
    if root in blocked:
        return 1
    read_inventory(store)
    checks = {}
    if verify:
        for entry_key, (path, identity, invocation) in files.items():
            if matches_direct(invocation, path) and probe_rule(path):
                checked = time.time_ns()
                try:
                    checks[entry_key] = (probe(path, root, identity, checked), checked)
                except (OSError, InventoryError) as exc:
                    issue(errors, "probe_unavailable", path, exc)

    store.parent.mkdir(parents=True, exist_ok=True)
    with locked(store):
        document, original = read_inventory(store)
        rows = {key(row["path"]): row for row in document["tools"]}
        for entry_key, (path, identity, invocation) in files.items():
            row = rows.get(entry_key, {})
            evidence, checked = checks.get(entry_key, (None, 0))
            previous = row.get("verification", {})
            try:
                ensure_current(path, root, identity)
                if previous.get("status") == "verified" or (evidence and evidence["status"] == "verified"):
                    digest = current_digest(path, root, identity)
                    if previous.get("status") == "verified" and previous.get("sha256") != digest:
                        unverify(row)
                    if evidence and evidence["status"] == "verified" and evidence["sha256"] != digest:
                        evidence = None
                        issue(errors, "probe_changed", path, "file content changed after the version check")
            except (FileNotFoundError, NotADirectoryError) as exc:
                if row and row.get("observed_at_ns", 0) <= started:
                    counts["marked_missing"] += row["presence"] == "present"
                    missing(row, started)
                issue(errors, "observation_changed", path, exc)
                continue
            except FileChanged as exc:
                if row and row.get("observed_at_ns", 0) <= started:
                    unverify(row)
                    row["observed_at_ns"] = started
                issue(errors, "observation_changed", path, exc)
                continue
            except (OSError, InventoryError) as exc:
                issue(errors, "observation_changed", path, exc)
                continue
            if row.get("observed_at_ns", 0) <= started:
                counts["updated" if row else "added"] += 1
                observe(row, path, identity, invocation, started)
                row["scan_root"] = str(root)
                rows[entry_key] = row
            if (row.get("presence") == "present" and row.get("fingerprint") == identity
                    and invocation_agrees(row.get("invocation"), invocation)):
                evidence_for(row, evidence, checked)

        for entry_key, row in rows.items():
            path = Path(row["path"])
            if (entry_key in files or not path.is_relative_to(root) or row.get("observed_at_ns", 0) > started
                    or any(parent in blocked for parent in (path, *path.parents))):
                continue
            try:
                info = scoped_stat(path, root)
            except (FileNotFoundError, NotADirectoryError):
                counts["marked_missing"] += row["presence"] == "present"
                missing(row, started)
            except OSError as exc:
                issue(errors, "skipped_link" if isinstance(exc, LinkSkipped) else "traversal", path, exc)
            else:
                if not stat.S_ISREG(info.st_mode):
                    counts["marked_missing"] += row["presence"] == "present"
                    missing(row, started)
                elif row["presence"] == "present" and not candidate(path, info, root)[0]:
                    observe(row, path, fingerprint(info), None, started)
                    counts["updated"] += 1
        document["tools"] = ordered(rows.values())
        save(store, document, original)
        response["tools"] = [row for row in document["tools"] if Path(row["path"]).is_relative_to(root)]
    return int(any(error["kind"] != "skipped_link" for error in errors))


def lookup(document, path):
    return next((row for row in document["tools"] if key(row["path"]) == key(path)), None)


def verify_exact(store, requested, response):
    errors = response["errors"]
    row = lookup(read_inventory(store)[0], requested)
    if row is None:
        issue(errors, "not_registered", requested, "no record for that exact path")
        return 1
    path = Path(row["path"])
    root = absolute(row.get("scan_root", str(path.parent)))
    if not path.is_relative_to(root):
        raise InventoryError(f"path falls outside its registered scan root: {path}")
    response["tools"] = [row]
    started = time.time_ns()
    evidence = None
    identity = None
    try:
        info = scoped_stat(path, root)
        if str(requested) != str(path) and file_id(scoped_stat(requested, root)) != file_id(info):
            raise FileChanged("requested path identifies a different file")
        if executable(path, info):
            if not probe_rule(path) or not matches_direct(row["invocation"], path):
                issue(errors, "unsupported_probe", path, "requires a built-in rule and a direct invocation with no prefix arguments")
                return 1
            identity = fingerprint(info)
            evidence = probe(path, root, identity, started)
    except (FileNotFoundError, NotADirectoryError):
        pass

    with locked(store):
        document, original = read_inventory(store)
        latest = lookup(document, requested)
        if latest is None:
            raise FileChanged(f"inventory record disappeared: {path}")
        response["tools"] = [latest]
        try:
            info = scoped_stat(path, root)
            if not stat.S_ISREG(info.st_mode):
                raise FileNotFoundError(f"the registered program is no longer a regular file: {path}")
        except (FileNotFoundError, NotADirectoryError) as exc:
            if latest.get("observed_at_ns", 0) <= started:
                missing(latest, started)
                save(store, document, original)
            issue(errors, "probe_missing", path, exc)
            return 1
        current = fingerprint(info)
        if not executable(path, info):
            if latest.get("observed_at_ns", 0) <= started and not candidate(path, info, root)[0]:
                observe(latest, path, current, None, started)
                save(store, document, original)
            issue(errors, "unsupported_probe", path, "no supported executable version check for this file")
            return 1
        if evidence is None or current != identity or not matches_direct(latest["invocation"], path):
            raise FileChanged(f"path or invocation changed before verification was saved: {path}")
        if evidence["status"] == "verified" and current_digest(path, root, identity) != evidence["sha256"]:
            raise FileChanged(f"file content changed before verification was saved: {path}")
        if latest.get("observed_at_ns", 0) <= started:
            observe(latest, path, identity, latest["invocation"], started)
        elif latest["presence"] != "present" or latest.get("fingerprint") != identity:
            raise FileChanged(f"a newer observation superseded the version check: {path}")
        if latest.get("probe_started_at_ns", 0) <= started:
            evidence_for(latest, evidence, started)
            save(store, document, original)
    if latest["verification"]["status"] == "verified":
        return 0
    issue(errors, "probe_failed", path, latest["verification"].get("reason", "version check failed"))
    return 1


def parser():
    cli = JsonParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--data-root", required=True, help="directory containing tools.json")
    commands = cli.add_subparsers(dest="command", required=True)
    scanning = commands.add_parser("scan", allow_abbrev=False, description="Return counts and a sample from the scanned tree.")
    scanning.add_argument("directory")
    scanning.add_argument("--verify", action="store_true", help="run eligible built-in version checks")
    pruning = commands.add_parser("prune", allow_abbrev=False,
                                  description="Remove entries whose path is gone; --apply writes the change.")
    pruning.add_argument("directory", nargs="?", default=None, help="only entries under this directory")
    pruning.add_argument("--apply", action="store_true", help="write the pruned inventory")
    listing = commands.add_parser("list", allow_abbrev=False)
    listing.add_argument("name", nargs="?", help="case-insensitive substring of the saved name")
    commands.add_parser("verify", allow_abbrev=False).add_argument("path")
    return cli


def prune(store, directory, apply, response):
    """Drop entries whose path is gone (optionally limited to one directory)."""
    document, raw = read_inventory(store)
    scope = absolute(directory).resolve() if directory else None
    keep, dropped = [], []
    for row in document["tools"]:
        path = row.get("path")
        if scope is not None:
            try:
                parent = Path(str(path)).resolve()
            except (OSError, ValueError):
                parent = None
            inside = parent is not None and (parent == scope or scope in parent.parents)
            if not inside:
                keep.append(row)
                continue
        gone = not path or not os.path.lexists(str(path))
        (dropped if gone else keep).append(row)
    response["removed"] = [{"name": row.get("name"), "path": row.get("path")} for row in dropped]
    response["tools"] = keep
    if apply and dropped:
        document["tools"] = keep
        save(store, document, raw)
    return 0


def main(argv=None):
    response = {"schema_version": SCHEMA_VERSION, "inventory_path": None, "tools": [], "counts": {}, "errors": []}
    status = 0
    try:
        args = parser().parse_args(argv)
    except HelpRequested as exc:
        response["help"] = str(exc)
    except InventoryError as exc:
        issue(response["errors"], "usage", None, exc)
        status = 2
    else:
        try:
            # The host may deliberately place its data root behind a link or junction.
            # Resolve that configured root, while discovery keeps the user's scan tree literal.
            store = absolute(args.data_root).resolve() / "tools.json"
            response["inventory_path"] = str(store)
            if args.command == "scan":
                root = absolute(args.directory)
                response["scan_root"] = str(root)
                status = scan(store, root, args.verify, response)
            elif args.command == "prune":
                status = prune(store, args.directory, args.apply, response)
            elif args.command == "verify":
                requested = absolute(args.path)
                response["requested_path"] = str(requested)
                status = verify_exact(store, requested, response)
            else:
                query = (args.name or "").casefold()
                response["tools"] = ordered(row for row in read_inventory(store)[0]["tools"] if query in row["name"].casefold())
        except (OSError, ValueError, TypeError, RuntimeError, KeyboardInterrupt) as exc:
            path = getattr(exc, "filename", None) or response.get("requested_path") or response["inventory_path"]
            issue(response["errors"], "skipped_link" if isinstance(exc, LinkSkipped) else "inventory_error", path,
                  str(exc) or "interrupted")
            status = 1
    tools, errors, counts = response["tools"], response["errors"], response["counts"]
    present = [row for row in tools if row["presence"] == "present"]
    counts.update(total=len(tools), present=len(present), missing=len(tools) - len(present), errors=len(errors))
    for state in ("unverified", "verified", "failed"):
        counts[state] = sum(row["verification"]["status"] == state for row in present)
    for field in ("tools", "errors"):
        if (field == "errors" or "scan_root" in response) and len(response[field]) > SAMPLE_LIMIT:
            counts[f"omitted_{field}"] = len(response[field]) - SAMPLE_LIMIT
            response[field] = response[field][:SAMPLE_LIMIT]
    sys.stdout.buffer.write(json_bytes(response))
    return status


if __name__ == "__main__":
    sys.exit(main())
