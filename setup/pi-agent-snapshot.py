#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受管文件的内容指纹比较；不是备份，也不证明部署成功。

snapshot OUT / diff BEFORE AFTER；SEEP_AGENT_DIR 覆盖默认 ~/.pi/agent。
返回码：0 快照成功或无变化，1 内容有变化，2 无法验证。
旧版裸文件字典缺少根和范围证据，diff 明确拒绝；请重新采集两份快照。

范围依据 install-pi.ps1、install.sh 与 kettu-bot/install-kettu-bot.ps1：
根配置和提示词、skills/、extensions/（包括 cmd-guard）、
seep-inventory/tool_inventory.py 及根库存 tools.json。缓存不参与比较。
额外共享技能根、安装收据待上游约定后接入；不推测路径或扫描用户目录。
缺失的单个目标允许作为增删；整个范围没有文件则无法验证。
拒绝范围内的链接/重解析点，避免越界或静默遗漏。
快照只是逐文件采样，调用方应在没有并发写入时采集。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile

FORMAT_VERSION = 2
TARGETS = [
    "mcp.json", "settings.json", "AGENTS.md", "seep-system.md", "SYSTEM.md",
    "seep-inventory/tool_inventory.py", "tools.json",
]
DIRS = ["skills", "extensions"]
SKIP_DIRS = {
    "node_modules", "__pycache__", ".git", "seep-venv", "py312-venv",
    ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}


class SnapshotError(ValueError):
    """Incomplete, invalid or incomparable evidence."""


def agent_root() -> str:
    return os.environ.get("SEEP_AGENT_DIR") or os.path.join(
        os.path.expanduser("~"), ".pi", "agent")


def scope() -> dict:
    return {
        "targets": TARGETS[:], "directories": DIRS[:],
        "skip_directories": sorted(SKIP_DIRS), "hash": "sha256",
    }


def is_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def inspect(path: str):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if is_link(info):
        raise SnapshotError("链接/重解析点不在扫描约定内: %s" % path)
    return info


def fingerprint(path: str) -> dict:
    original = inspect(path)
    if original is None or not stat.S_ISREG(original.st_mode):
        raise SnapshotError("不是可读普通文件: %s" % path)
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        started = os.fstat(stream.fileno())
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
        finished = os.fstat(stream.fileno())
    current = inspect(path)

    def signature(info, include_ctime=True):
        if info is None:
            return None
        fields = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        return fields + ((info.st_ctime_ns,) if include_ctime else ())

    # Windows Python 3.12 lstat/fstat expose different ctime semantics.
    # Compare ctime within each interface; identity/size/mtime cross both.
    if (signature(original) != signature(current)
            or signature(started) != signature(finished)
            or signature(original, False) != signature(started, False)
            or signature(current, False) != signature(finished, False)):
        raise SnapshotError("采集期间文件发生变化: %s" % path)
    return {"sha": h.hexdigest(), "size": finished.st_size}


def collect(root: str) -> dict:
    info = inspect(root)
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise SnapshotError("agent 根不存在或不是目录: %s" % root)
    # Force a root listing: an unreadable root must not look like missing targets.
    with os.scandir(root) as entries:
        list(entries)
    rows = {}
    for name in TARGETS:
        # Check intermediate components before accessing nested targets.
        parts = name.split("/")
        parent = root
        for part in parts[:-1]:
            parent = os.path.join(parent, part)
            info = inspect(parent)
            if info is None:
                break
            if not stat.S_ISDIR(info.st_mode):
                raise SnapshotError("目标父路径不是目录: %s" % parent)
        else:
            path = os.path.join(root, *parts)
            if inspect(path) is not None:
                rows[name] = fingerprint(path)

    def walk(directory):
        with os.scandir(directory) as entries:
            children = sorted(entries, key=lambda entry: entry.name)
        for entry in children:
            info = entry.stat(follow_symlinks=False)
            if entry.name in SKIP_DIRS and stat.S_ISDIR(info.st_mode):
                continue
            if is_link(info):
                raise SnapshotError("链接/重解析点不在扫描约定内: %s" % entry.path)
            if stat.S_ISDIR(info.st_mode):
                walk(entry.path)
            else:
                rel = os.path.relpath(entry.path, root).replace(os.sep, "/")
                rows[rel] = fingerprint(entry.path)

    for name in DIRS:
        path = os.path.join(root, name)
        info = inspect(path)
        if info is None:
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise SnapshotError("受管目录类型错误: %s" % path)
        walk(path)
    if not rows:
        raise SnapshotError("扫描范围为空，无法验证: %s" % root)
    return rows


def managed_path(name: str) -> bool:
    if not isinstance(name, str) or not name or any(c in name for c in ("\\", ":", "\0")):
        return False
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    return name in TARGETS or (
        len(parts) > 1 and parts[0] in DIRS
        and not any(part in SKIP_DIRS for part in parts[:-1]))


def validate(document) -> dict:
    if not isinstance(document, dict):
        raise SnapshotError("快照必须是 JSON 对象")
    if "schema_version" not in document:
        raise SnapshotError("旧格式或缺少版本：请重新采集两份快照（缺少根/范围证据）")
    if type(document["schema_version"]) is not int or document["schema_version"] != FORMAT_VERSION:
        raise SnapshotError("不支持的快照版本，请用本版重新采集")
    if set(document) != {"schema_version", "root", "scope", "files"}:
        raise SnapshotError("快照字段不完整或含未知状态")
    root = document["root"]
    if (not isinstance(root, str) or not root or "\0" in root
            or not os.path.isabs(root) or os.path.normcase(os.path.normpath(root)) != root):
        raise SnapshotError("快照根目录无效或未规范化")
    if document["scope"] != scope():
        raise SnapshotError("扫描范围或摘要算法不同，请重新采集两份快照")
    rows = document["files"]
    if not isinstance(rows, dict) or not rows:
        raise SnapshotError("快照文件集合为空或无效")
    for name, row in rows.items():
        if not managed_path(name):
            raise SnapshotError("文件路径越界或不在扫描范围: %s" % name)
        if (not isinstance(row, dict) or set(row) != {"sha", "size"}
                or not isinstance(row["sha"], str)
                or re.fullmatch(r"[0-9a-f]{64}", row["sha"]) is None
                or type(row["size"]) is not int or row["size"] < 0):
            raise SnapshotError("无效的文件指纹（包括 ERR 状态）: %s" % name)
    return document


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotError("JSON 含重复字段: %s" % key)
        result[key] = value
    return result


def read_snapshot(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as stream:
        return validate(json.load(stream, object_pairs_hook=unique_object))


def output_in_scope(root: str, destination: str, path_module=os.path) -> bool:
    root = path_module.normcase(path_module.realpath(root))
    destination = path_module.normcase(path_module.realpath(destination))
    # relpath raises on separate Windows drives/UNC shares.
    if path_module.splitdrive(root)[0] != path_module.splitdrive(destination)[0]:
        return False
    relative = path_module.relpath(destination, root).replace(path_module.sep, "/")
    targets = {path_module.normcase(name).replace(path_module.sep, "/")
               for name in TARGETS}
    directories = {path_module.normcase(name) for name in DIRS}
    return relative in targets or relative.split("/")[0] in directories


def cmd_snapshot(out: str) -> int:
    root = os.path.normcase(os.path.realpath(os.path.abspath(agent_root())))
    destination = os.path.abspath(out)
    if output_in_scope(root, destination):
        raise SnapshotError("输出不能覆盖受管文件或写入扫描范围: %s" % out)
    document = validate({
        "schema_version": FORMAT_VERSION, "root": root,
        "scope": scope(), "files": collect(root),
    })
    # A failed collection/write must never truncate a previous valid snapshot.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n",
                dir=os.path.dirname(destination), prefix=".pi-snapshot-",
                suffix=".tmp", delete=False) as stream:
            temporary = stream.name
            json.dump(document, stream, ensure_ascii=False, indent=1, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.unlink(temporary)
    print("  目录  : %s" % root)
    print("  条目  : %d" % len(document["files"]))
    print("  已写出: %s" % out)
    return 0


def cmd_diff(before: str, after: str) -> int:
    a, b = read_snapshot(before), read_snapshot(after)
    if a["root"] != b["root"]:
        raise SnapshotError("快照根目录不同，无法比较")
    a, b = a["files"], b["files"]
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])

    def show(label, items, limit=12):
        if not items:
            return
        print("  %s: %d" % (label, len(items)))
        for item in items[:limit]:
            print("      %s" % item)
        if len(items) > limit:
            print("      … 另 %d 项" % (len(items) - limit))

    show("新增", added)
    show("删除", removed)
    show("变更", changed)
    if added or removed or changed:
        print("  结论: 有漂移（共 %d 处）" % (len(added) + len(removed) + len(changed)))
        return 1
    print("  结论: 无漂移（仅限声明根与扫描范围内的文件内容）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    snapshot = sub.add_parser("snapshot", help="拍快照")
    snapshot.add_argument("out")
    diff = sub.add_parser("diff", help="比对两份快照")
    diff.add_argument("before")
    diff.add_argument("after")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "snapshot":
            return cmd_snapshot(args.out)
        return cmd_diff(args.before, args.after)
    except (OSError, ValueError, RecursionError) as exc:
        print("[无法验证] %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
