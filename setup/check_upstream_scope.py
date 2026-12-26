"""Validate the CI sync selection and Git changes from the repository root."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


RULES = Path("setup/upstream-rules.json")
CACHE = "setup/.upstream-shas.json"


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate rule key: {key!r}")
        result[key] = value
    return result


def validate_entry(path, info):
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"link or reparse point: {path!r}")
    if stat.S_ISDIR(info.st_mode):
        return True
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"not a standalone regular file: {path!r}")
    return False


def check_location(path, *, directory=False):
    # Check parents from the root down, before inspecting any child through them.
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return  # New and deleted files are allowed.
        if validate_entry(part, info) != (part != path or directory):
            raise ValueError(f"invalid sync path: {part!r}")


def check_tree(boundary):
    # Unchanged and ignored links are invisible to git status, even before writes.
    pending = [boundary] if Path(boundary).exists() else []
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                # Windows DirEntry.stat() omits the link count.
                if validate_entry(entry.path, os.lstat(entry.path)):
                    pending.append(entry.path)


def boundaries(target):
    check_location(RULES)
    check_location(Path(CACHE))
    manifest = json.loads(RULES.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    rules = manifest.get("upstreams") if isinstance(manifest, dict) else None
    if not isinstance(rules, dict) or not rules:
        raise ValueError("invalid upstream manifest")

    result = {}
    for key, rule in rules.items():
        if key == "all" or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key):
            raise ValueError(f"invalid target name: {key!r}")
        if not isinstance(rule, dict) or rule.get("name", key) != key:
            raise ValueError(f"invalid rule for {key!r}")
        enabled = rule.get("ci_enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError(f"ci_enabled must be a boolean for {key!r}")
        if target not in ("all", key):
            continue
        if not enabled:
            reason = "false" if "ci_enabled" in rule else "missing"
            print(f"Skipping {key}: ci_enabled={reason}", file=sys.stderr)
            continue
        boundary = rule.get("allowed_boundary")
        if boundary != f"Tool/upstream/{key}" or rule.get("target_dir") != boundary:
            raise ValueError(f"invalid boundary for {key!r}")
        check_location(Path(boundary), directory=True)
        result[key] = boundary
    if not result:
        raise ValueError(f"no enabled CI target for {target!r}")
    return result


def git(*args, data=b""):
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def records(data, *, cached):
    """Yield (status, paths) without splitting or unquoting Git path bytes."""
    if data and not data.endswith(b"\0"):
        raise ValueError("unterminated Git output")
    fields = iter(data.split(b"\0")[:-1])
    for field in fields:
        if cached:
            status = field
            if not re.fullmatch(rb"[AMD]|[RC](?:0[0-9]{2}|100)", status):
                raise ValueError(f"unexpected cached status: {status!r}")
            first = next(fields, None)
        else:
            status = field[:2]
            if field[2:3] != b" " or status not in (
                b"??", b" M", b" D", b"A ", b"M ", b"D ", b"R ", b"C "
            ):
                raise ValueError(f"unexpected worktree status: {status!r}")
            first = field[3:]
        # Porcelain -z reports destination first, diff -z reports source first.
        paths = (first, next(fields, None)) if status.startswith((b"R", b"C")) else (first,)
        if not all(paths):
            raise ValueError("missing Git path")
        yield status, paths


def check_paths(paths, boundary):
    for raw in paths:
        name = os.fsdecode(raw)
        if name != CACHE and not name.startswith(boundary + "/"):
            raise ValueError(f"out-of-scope path: {name!r}")
        if "\\" in name or any(part.lower() in ("", ".", "..", ".git") for part in name.split("/")):
            raise ValueError(f"ambiguous path: {name!r}")
        check_location(Path(name))


def status():
    return git(
        "status", "--porcelain=v1", "-z", "--untracked-files=all",
        "--ignore-submodules=none", "--find-renames",
    )


def stage(boundary):
    files = []
    for code, paths in records(status(), cached=False):
        check_paths(paths, boundary)
        if code not in (b"??", b" M", b" D"):
            raise ValueError("unexpected staged changes before git add")
        files.extend(paths)
    if files:
        git(
            "--literal-pathspecs", "add", "--pathspec-from-file=-", "--pathspec-file-nul",
            data=b"\0".join(files) + b"\0",
        )


def staged(boundary):
    diff = git(
        "diff", "--cached", "--name-status", "-z", "--find-renames",
        "--ignore-submodules=none", "--no-ext-diff", "HEAD", "--",
    )
    for _, paths in records(diff, cached=True):
        check_paths(paths, boundary)
    current = status()
    for code, paths in records(current, cached=False):
        check_paths(paths, boundary)
        if code[1:] != b" ":
            raise ValueError("unstaged changes after git add")
    if bool(current) != bool(diff):
        raise ValueError("inconsistent Git status and index")
    return "ready" if diff else "empty"


def confirm_update(report):
    # Older checkers also return 2 on a failed lookup or a boundary violation.
    lines = report.strip().splitlines()
    if not lines or lines[-1].strip() != "[*] 检查结论: 上游仓库有新版本发布，可运行同步指令合并。":
        raise ValueError("missing successful update result")
    revisions = re.findall(r"^\s*\[\.\.\] 远程最新 SHA: ([0-9a-f]{10})$", report, re.MULTILINE)
    if len(revisions) != 1:
        raise ValueError("missing or ambiguous remote revision")
    return revisions[0]


def verify_cache(target, revision):
    # A failed sync must not turn a cache rewrite into a successful update.
    before = json.loads(git("show", f"HEAD:{CACHE}"), object_pairs_hook=unique_keys)
    after = json.loads(git("show", f":{CACHE}"), object_pairs_hook=unique_keys)
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("invalid revision cache")
    old = before.pop(target, None)
    new = after.pop(target, None)
    if not isinstance(new, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", new):
        raise ValueError(f"invalid revision for {target!r}")
    if not re.fullmatch(r"[0-9a-f]{10}", revision) or not new.startswith(revision):
        raise ValueError("staged revision differs from the checked revision")
    if before != after or old == new:
        raise ValueError(f"expected only the revision of {target!r} to change")


def main():
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("action", choices=("targets", "clean", "update", "stage", "staged", "verify-cache"))
    parser.add_argument("target")
    args = parser.parse_args()
    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("run from the repository root")
    selected = boundaries(args.target)
    if args.action == "targets":
        print(*selected, sep="\n")
        return
    if args.target == "all":
        raise ValueError("expected one CI target")
    boundary = selected[args.target]
    if args.action == "update":
        print(confirm_update(sys.stdin.read()))
    elif args.action == "verify-cache":
        verify_cache(args.target, sys.stdin.read().strip())
    elif args.action == "clean":
        check_tree(boundary)
        if status():
            raise ValueError("expected a clean index and worktree before sync")
    elif args.action == "stage":
        check_tree(boundary)
        stage(boundary)
    else:
        print(staged(boundary))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"upstream scope check failed: {error}")
