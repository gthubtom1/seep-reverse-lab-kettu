#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受管文件的内容指纹比较；不是备份，也不证明部署成功。

snapshot OUT [--shared-root DIR] / diff BEFORE AFTER。
Pi 根按 SEEP_AGENT_DIR、PI_CODING_AGENT_DIR、~/.pi/agent 的顺序选取。
返回码：0 快照成功或无变化，1 内容有变化，2 无法验证。
旧版裸文件字典缺少根和范围证据，diff 明确拒绝；请重新采集两份快照。

范围依据 install-pi.ps1、install.sh 与 kettu-bot/install-kettu-bot.ps1：
根配置和提示词、skills/、extensions/（包括 cmd-guard）、
seep-inventory/tool_inventory.py 及根库存 tools.json。缓存不参与比较。
Pi 收据可选，显式共享根必须有收据。收据本身和列明项按实采集，目录只记存在性。
共享根不枚举。diff 只读快照，不依赖采集时的目录仍然存在。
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
from pathlib import Path

FORMAT_VERSION = 2
RECEIPT = ".seep-install-receipt.json"
RESERVED = {RECEIPT, "auth.json", "models.json", "mcp.json", "settings.json"}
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
    return (os.environ.get("SEEP_AGENT_DIR") or os.environ.get("PI_CODING_AGENT_DIR")
            or os.path.join(os.path.expanduser("~"), ".pi", "agent"))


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
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise SnapshotError("硬链接不在扫描约定内: %s" % path)
    return info


def checked_root(path: str) -> str:
    if not path:
        raise SnapshotError("根目录不能为空")
    absolute = Path(os.path.abspath(path))
    # realpath 会消掉链接证据，先逐级检查用户给出的路径。
    for component in [*reversed(absolute.parents), absolute]:
        info = inspect(str(component))
        if info is None or not stat.S_ISDIR(info.st_mode):
            raise SnapshotError("根路径不存在或不是目录: %s" % component)
    return os.path.normcase(os.path.realpath(absolute))


def contains(root: str, path: str) -> bool:
    return (os.path.splitdrive(root)[0] == os.path.splitdrive(path)[0]
            and os.path.commonpath([root, path]) == root)


def check_separate(root: str, shared: str):
    if contains(root, shared) or contains(shared, root):
        raise SnapshotError("Pi 根和共享根不能重叠")


def fingerprint(path: str, capture=None) -> dict:
    original = inspect(path)
    if original is None or not stat.S_ISREG(original.st_mode):
        raise SnapshotError("不是可读普通文件: %s" % path)
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        started = os.fstat(stream.fileno())
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
            if capture is not None:
                capture.extend(chunk)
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


def inspect_relative(root: str, name: str):
    parts = name.split("/")
    path = root
    for part in parts[:-1]:
        path = os.path.join(path, part)
        info = inspect(path)
        if info is None:
            return path, None
        if not stat.S_ISDIR(info.st_mode):
            raise SnapshotError("目标父路径不是目录: %s" % path)
    path = os.path.join(path, parts[-1])
    return path, inspect(path)


def collect(root: str) -> dict:
    # Force a root listing: an unreadable root must not look like missing targets.
    with os.scandir(root) as entries:
        list(entries)
    rows = {}
    for name in TARGETS:
        path, info = inspect_relative(root, name)
        if info is not None:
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
    return rows


def relative_path(name: str) -> bool:
    if not isinstance(name, str) or not name or any(c in name for c in ("\\", ":", "\0")):
        return False
    return all(part not in {"", ".", ".."} for part in name.split("/"))


def managed_path(name: str) -> bool:
    if not relative_path(name):
        return False
    parts = name.split("/")
    return name in TARGETS or (
        len(parts) > 1 and parts[0] in DIRS
        and not any(part in SKIP_DIRS for part in parts[:-1]))


def valid_fingerprint(row, *, receipt=False) -> bool:
    fields = {"kind", "sha", "size"} if receipt else {"sha", "size"}
    return (isinstance(row, dict) and set(row) == fields
            and (not receipt or row["kind"] == "file")
            and isinstance(row["sha"], str)
            and re.fullmatch(r"[0-9a-f]{64}", row["sha"]) is not None
            and type(row["size"]) is int and row["size"] >= 0)


def check_entries(entries):
    if not isinstance(entries, dict):
        raise SnapshotError("收据条目必须是对象")
    seen = {}
    for name, kind in entries.items():
        if (not relative_path(name) or name.split("/")[0].casefold() in RESERVED
                or any(part.endswith((".", " ")) for part in name.split("/"))
                or Path(name).is_reserved() or kind not in ("file", "dir")):
            raise SnapshotError("收据路径越界或类型无效: %s" % name)
        key = os.path.normcase(name)
        if key in seen:
            raise SnapshotError("收据路径重复: %s" % name)
        seen[key] = kind
    for key in seen:
        if any(seen.get(str(parent)) == "file" for parent in Path(key).parents):
            raise SnapshotError("收据文件不能作为父目录: %s" % key)


def read_receipt(root, role, rows):
    path = os.path.join(root, RECEIPT)
    info = inspect(path)
    if info is None and role == "pi":
        return None
    if info is None or not stat.S_ISREG(info.st_mode):
        raise SnapshotError("缺少独立的普通文件收据: %s" % path)
    raw = bytearray()
    rows[RECEIPT] = fingerprint(path, raw)
    receipt = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    # v2 adds only opaque JSON item fingerprints. JSON files are already in TARGETS.
    if isinstance(receipt, dict) and receipt.get("schema_version") == 2:
        config = receipt.pop("config", None)
        if (role != "pi" or type(receipt["schema_version"]) is not int or not isinstance(config, dict)
                or not config or config.keys() - {"mcpServers", "packages"}):
            raise SnapshotError("配置收据作用域无效")
        for hashes in config.values():
            if (not isinstance(hashes, list) or not hashes
                    or not all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) for h in hashes)
                    or len(hashes) != len(set(hashes))):
                raise SnapshotError("配置收据指纹无效")
        receipt["schema_version"] = 1
    if (not isinstance(receipt, dict) or set(receipt) != {"schema_version", "scope", "root", "entries"}
            or type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1
            or receipt["scope"] != role or receipt["root"] != root
            or not isinstance(receipt["entries"], dict)):
        raise SnapshotError("收据格式、范围或根目录无效: %s" % path)
    entries = {}
    for name, row in receipt["entries"].items():
        if row != {"kind": "dir"} and not valid_fingerprint(row, receipt=True):
            raise SnapshotError("收据条目无效: %s" % name)
        entries[name] = row["kind"]
    check_entries(entries)
    return entries


def collect_root(root, role):
    rows = collect(root) if role == "pi" else {}
    result = {"root": root, "files": rows}
    entries = read_receipt(root, role, rows)
    if entries is None:
        return result
    result["entries"] = entries
    # 只沿列明路径逐级检查。缺失项留给 diff 报告删除，绝不沿用收据中的旧指纹。
    for name, kind in entries.items():
        path, info = inspect_relative(root, name)
        if info is None:
            continue
        if kind == "dir" and stat.S_ISDIR(info.st_mode):
            rows[name] = {"kind": "dir"}
        elif kind == "file" and stat.S_ISREG(info.st_mode):
            if name not in rows:
                rows[name] = fingerprint(path)
        else:
            raise SnapshotError("收据目标类型不符: %s" % path)
    return result


def validate_root(data, shared=False):
    root, rows = data["root"], data["files"]
    if (not isinstance(root, str) or not root or "\0" in root
            or not os.path.isabs(root) or os.path.normcase(os.path.normpath(root)) != root):
        raise SnapshotError("快照根目录无效或未规范化")
    if not isinstance(rows, dict) or not rows:
        raise SnapshotError("快照文件集合为空或无效")
    if ("entries" in data) != (RECEIPT in rows) or (shared and RECEIPT not in rows):
        raise SnapshotError("快照缺少收据或条目范围")
    entries = data.get("entries", {})
    check_entries(entries)
    for name, row in rows.items():
        if name != RECEIPT and name not in entries and (shared or not managed_path(name)):
            raise SnapshotError("文件路径越界或不在扫描范围: %s" % name)
        if entries.get(name) == "dir":
            if row != {"kind": "dir"}:
                raise SnapshotError("目录状态无效: %s" % name)
        elif not valid_fingerprint(row):
            raise SnapshotError("无效的文件指纹（包括 ERR 状态）: %s" % name)


def validate(document) -> dict:
    if not isinstance(document, dict):
        raise SnapshotError("快照必须是 JSON 对象")
    if "schema_version" not in document:
        raise SnapshotError("旧格式或缺少版本：请重新采集两份快照（缺少根/范围证据）")
    if type(document["schema_version"]) is not int or document["schema_version"] != FORMAT_VERSION:
        raise SnapshotError("不支持的快照版本，请用本版重新采集")
    if set(document) - {"entries", "shared"} != {"schema_version", "root", "scope", "files"}:
        raise SnapshotError("快照字段不完整或含未知状态")
    if document["scope"] != scope():
        raise SnapshotError("扫描范围或摘要算法不同，请重新采集两份快照")
    validate_root(document)
    if "shared" in document:
        shared = document["shared"]
        if not isinstance(shared, dict) or set(shared) != {"root", "entries", "files"}:
            raise SnapshotError("共享快照字段无效")
        validate_root(shared, shared=True)
        check_separate(document["root"], shared["root"])
    return document


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotError("JSON 含重复字段: %s" % key)
        result[key] = value
    return result


def read_snapshot(path: str) -> dict:
    info = inspect(path)
    if info is None or not stat.S_ISREG(info.st_mode):
        raise SnapshotError("快照不是普通文件: %s" % path)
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
               for name in [*TARGETS, *RESERVED]}
    directories = {path_module.normcase(name) for name in DIRS}
    return relative in targets or relative.split("/")[0] in directories


def cmd_snapshot(out: str, shared_root=None) -> int:
    root = checked_root(agent_root())
    shared = checked_root(shared_root) if shared_root is not None else None
    if shared:
        check_separate(root, shared)
    destination = os.path.abspath(out)
    checked_root(os.path.dirname(destination))
    inspect(destination)
    resolved = os.path.normcase(os.path.realpath(destination))
    if output_in_scope(root, destination) or (shared and contains(shared, resolved)):
        raise SnapshotError("输出不能覆盖受管文件或写入扫描范围: %s" % out)
    document = {"schema_version": FORMAT_VERSION, "scope": scope(), **collect_root(root, "pi")}
    if contains(root, resolved):
        relative = os.path.relpath(resolved, root)
        if any(relative == os.path.normcase(name) for name in document.get("entries", {})):
            raise SnapshotError("输出不能覆盖收据列明项: %s" % out)
    if shared:
        document["shared"] = collect_root(shared, "shared")
    validate(document)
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
    if shared:
        print("  共享根: %s（%d 项）" % (shared, len(document["shared"]["files"])))
    print("  已写出: %s" % out)
    return 0


def diff_rows(document):
    rows = dict(document["files"])
    if "shared" in document:
        # 冒号不允许出现在相对路径中，两个根的同名项不会互相覆盖。
        for name, row in document["shared"]["files"].items():
            rows["shared:" + name] = row
    return rows


def cmd_diff(before: str, after: str) -> int:
    a, b = read_snapshot(before), read_snapshot(after)
    if a["root"] != b["root"]:
        raise SnapshotError("快照根目录不同，无法比较")
    if a.get("shared", {}).get("root") != b.get("shared", {}).get("root"):
        raise SnapshotError("共享根或扫描范围不同，无法比较")
    a, b = diff_rows(a), diff_rows(b)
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
    print("  结论: 无漂移（仅限声明范围内的文件内容与列明目录的存在性）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    snapshot = sub.add_parser("snapshot", help="拍快照")
    snapshot.add_argument("out")
    snapshot.add_argument("--shared-root", help="仅采集该共享根的收据及列明项")
    diff = sub.add_parser("diff", help="比对两份快照")
    diff.add_argument("before")
    diff.add_argument("after")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "snapshot":
            return cmd_snapshot(args.out, args.shared_root)
        return cmd_diff(args.before, args.after)
    except (OSError, ValueError, RecursionError) as exc:
        print("[无法验证] %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
