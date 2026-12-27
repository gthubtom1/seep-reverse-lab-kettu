#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Seep Lab — `~/.pi/agent/mcp.json` 安全增量合并器（跨平台，纯标准库）

为什么需要它
------------
`setup/install.sh` 原先用一行 `sed "s|<SEEP_ROOT>|$ROOT|g" template > mcp.json`：
**整体覆盖**、**零备份**。用户自己加的 MCP 服务（x64dbg / 自建网关）和
playwright token 会被直接抹掉，而 `setup/update.sh` 头部还写着
"覆盖前自动备份到 backup-<时间戳>/" —— 那句承诺此前没有任何代码实现。

仅补齐缺失条目。更新已有的 seep、js-reverse 或显式启用的 ida 时，
用 --previous-template 提供独立的、占位符已展开的旧模板。当前 command 和
完整 args 必须与旧模板一致。仅更新新模板声明的启动字段，其余字段原样保留。
playwright 仅在缺失时新增。已有条目不需要变动时无需旧模板。

写盘规格：UTF-8 无 BOM、LF、无结尾换行（与 PowerShell 版一致，避免来回抖动）。
内容与磁盘一致时不写盘（避免 mtime 抖动导致 git 误报「已修改」）。

用法
----
    python setup/mcp-merge.py --root <repo> --python <interp>
    python setup/mcp-merge.py --root <repo> --python <interp> --dry-run
    python setup/mcp-merge.py --root <repo> --python <interp> --ida-root /path/to/ida
    python setup/mcp-merge.py ... --json      # 机器可读结果（供 update.sh 校验）

退出码：0 成功（含 unchanged）；1 配置无效或归属冲突；2 参数、模板或环境错误。
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time

MANAGED_ALWAYS = ("seep", "js-reverse")
ADD_IF_ABSENT = ("playwright",)
SUPPORTED = frozenset((*MANAGED_ALWAYS, *ADD_IF_ABSENT, "ida"))
# 两套安装默认值可能采用不同启动方式。别名只用来阻止重复新增，不证明归属。
SERVER_ALIASES = {"seep-js-reverse": "js-reverse", "seep-playwright": "playwright", "seep-ida": "ida"}


def default_target():
    agent = (os.environ.get("SEEP_AGENT_DIR") or os.environ.get("PI_CODING_AGENT_DIR")
             or os.path.expanduser("~/.pi/agent"))
    if not agent.strip():
        raise ValueError("Agent 目录不能为空白")
    return os.path.join(agent, "mcp.json")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 对象含重复键")
        result[key] = value
    return result


def checked_float(token):
    # 拒绝非有限数、溢出和经 json.dumps 回写会改变数值的舍入。
    value = float(token)
    try:
        number = Decimal(token)
        if number.is_finite() and number == Decimal(str(value)):
            return value
    except InvalidOperation:
        pass
    raise ValueError("JSON 数值无法无损回写")


def parse_object(raw: str) -> dict:
    data = json.loads(raw, object_pairs_hook=unique_object,
                      parse_float=checked_float, parse_constant=checked_float)
    if not isinstance(data, dict):
        raise ValueError("顶层必须是对象")
    return data


def parse_config(raw: str, *, template=False) -> dict:
    data = parse_object(raw)
    if any(k.casefold() == "mcpservers" and k != "mcpServers" for k in data):
        raise ValueError("mcp.json 字段大小写冲突")
    servers = data.get("mcpServers", None if template else {})
    if not isinstance(servers, dict):
        raise ValueError("mcpServers 必须是对象")
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            raise ValueError("条目 %s 必须是对象" % name)
        if "command" in entry or (template and name in SUPPORTED):
            command = entry.get("command")
            if not isinstance(command, str) or not command.strip():
                raise ValueError("条目 %s 的 command 必须是非空字符串" % name)
        args = entry.get("args", [])
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            raise ValueError("条目 %s 的 args 必须是字符串数组" % name)
    return data


def load_template(path: str, subs: dict) -> dict:
    raw = Path(path).read_text(encoding="utf-8-sig")
    for key, val in subs.items():
        raw = raw.replace(key, json.dumps(val, ensure_ascii=False)[1:-1])
    template = parse_config(raw, template=True)
    if SUPPORTED.isdisjoint(template["mcpServers"]):
        raise ValueError("文件模板 mcpServers 缺少受支持的服务条目")
    return template


def read_target(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("目标必须是独立的普通文件")
    return path.read_bytes()


def write_json(target: Path, payload: bytes, original: bytes | None, backup: bool) -> str | None:
    """先完成同目录暂存和独立备份，最后一次替换目标。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    dest = None
    try:
        with temp:
            temp.write(payload)
            temp.flush()
            os.fsync(temp.fileno())
        if backup and original is not None:
            prefix = time.strftime("backup-%Y%m%d-%H%M%S-")
            dest = Path(tempfile.mkdtemp(prefix=prefix, dir=target.parent)) / target.name
            shutil.copy2(target, dest)
            if dest.read_bytes() != original:
                raise OSError("备份与读取的原件不符")
        if read_target(target) != original:
            raise OSError("目标在合并期间已变动，请重试")
        os.replace(temp.name, target)
    except OSError:
        Path(temp.name).unlink(missing_ok=True)
        if dest is not None:
            dest.unlink(missing_ok=True)
            dest.parent.rmdir()
        raise
    return str(dest) if dest else None


def launch(entry):
    return {key: entry[key] for key in ("command", "args") if key in entry}


def launch_key(entry):
    # Windows 安装路径在两个入口中可能使用不同的分隔符。其余参数逐字匹配。
    def path_key(value):
        return value.replace("\\", "/") if re.match(r"^[A-Za-z]:[\\/]", value) else value

    return path_key(entry.get("command", "")), tuple(path_key(a) for a in entry.get("args", []))


def server_group(name):
    key = name.casefold()
    return SERVER_ALIASES.get(key, key)


def disabled(entry):
    return entry.get("disabled") is True or entry.get("enabled") is False


def merge(existing: dict, template: dict, ida_root: str | None, previous=None,
          *, managed=None, diagnostics=None) -> tuple[dict, dict]:
    """仅在旧模板能逐字段核对当前启动配置时更新；模板未声明的字段留给用户。"""
    if diagnostics is None:
        diagnostics = []
    servers = existing.get("mcpServers", {}).copy()
    old_servers = previous["mcpServers"] if previous else {}
    added, updated = [], []
    if managed is None:
        managed = MANAGED_ALWAYS + (("ida",) if ida_root else ())
    preserved = servers.keys() - set(managed)
    for name in managed + ADD_IF_ABSENT:
        if name not in template["mcpServers"]:
            continue
        wanted = template["mcpServers"][name]
        key = launch_key(wanted)
        group = server_group(name)
        matches = [entry for other, entry in servers.items()
                   if server_group(other) == group
                   or (key[0] and launch_key(entry) == key)]
        if any(disabled(entry) for entry in matches):
            diagnostics.append(f"{name} 存在已禁用的配置，保留禁用设置")
        if len(matches) > 1:
            diagnostics.append(f"{name} 存在多个匹配条目，保留原配置")
        if name not in servers:
            if matches:
                diagnostics.append(f"{name} 已有别名，跳过新增")
                continue
            servers[name] = wanted
            added.append(name)
            continue
        if name in ADD_IF_ABSENT:
            continue
        current = servers[name]
        fields = launch(wanted)
        actual = launch(current)
        prior = launch(old_servers.get(name, {}))
        # 新模板省略 args 时保留旧值，重试也必须能核对完整的启动配置。
        same_launch = actual.keys() == fields.keys() and launch_key(current) == key
        if same_launch or actual == {**prior, **fields}:
            continue
        if not prior or actual != prior:
            raise ValueError("条目 %s 归属冲突，当前启动配置无法用旧模板核验" % name)
        servers[name] = {**current, **fields}
        updated.append(name)

    result = {**existing, "mcpServers": servers} if added or updated else existing
    return result, {
        "added": sorted(added),
        "updated": sorted(updated),
        "preserved": sorted(preserved),
    }


def package_key(source, agent):
    # 版本和 tag 不参与去重。保留完整 scope，避免把不同发布者的同名包合并。
    npm = re.fullmatch(r"npm:((?:@[^/@\s]+/)?[^/@\s]+)(?:@[^/]+)?", source, re.I)
    if npm:
        return "npm:" + npm[1].casefold()

    local = source.replace("\\", "/")
    if local.startswith(("file:", "local:")):
        local = local.split(":", 1)[1]
    elif not local.startswith(("./", "../", "~/", "/")) and not re.match(r"^[A-Za-z]:/", local):
        return source.casefold()
    if not local or local.startswith("//"):
        return source.casefold()

    # 仅读取显式本地目录的包名，不导入包。缺少清单时用目录名作保守匹配。
    path = Path(local).expanduser()
    if agent is not None and (agent / path).is_dir():
        raw = read_target(agent / path / "package.json")
        if raw is not None:
            name = parse_object(raw.decode("utf-8-sig")).get("name")
            if isinstance(name, str) and name.strip():
                return "npm:" + name.casefold()
    name = path.name
    if path.parent.name.startswith("@"):
        name = path.parent.name + "/" + name
    return "npm:" + name.casefold()


# 仅凭包名提示可能存在的客户端，不能据此判断宿主是否加载了它们。
def client_candidate(key):
    if not key.startswith("npm:"):
        return False
    name = key[4:].rsplit("/", 1)[-1]
    return name in {"pi-mcp", "pi-mcp-extension", "pi-mcp-client", "pi-mcp-adapter"}


def merge_packages(settings, defaults, *, agent=None, diagnostics=None):
    packages = settings.get("packages", [])
    if not isinstance(packages, list) or not isinstance(defaults, list):
        raise ValueError("packages 必须是数组")
    if diagnostics is None:
        diagnostics = []
    sources = set()
    clients = []
    for index, package in enumerate(packages):
        record = package if isinstance(package, dict) else {}
        source = record.get("source", package)
        if not isinstance(source, str) or not source.strip():
            raise ValueError("包来源必须是非空字符串")
        key = package_key(source, agent)
        sources.add(key)
        if client_candidate(key):
            clients.append(index)
        if disabled(record):
            diagnostics.append(f"packages[{index}] 已禁用，保留原记录")
        if "extensions" in record:
            diagnostics.append(f"packages[{index}] 有扩展筛选设置，保留原记录")
    if len(clients) > 1:
        diagnostics.append(f"packages 中有多个可能的 MCP 客户端（索引 {clients}），已全部保留，请核对宿主加载情况")
    missing = []
    for name in defaults:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("默认包名无效")
        key = package_key(name, agent)
        if key in sources:
            continue
        if client_candidate(key):
            if clients:
                diagnostics.append("packages 已有可能的 MCP 客户端，跳过新增客户端")
                continue
            clients.append(len(packages) + len(missing))
        missing.append(name)
        sources.add(key)
    return {**settings, "packages": packages + missing} if missing else settings


def plan_pi_files(agent: Path, defaults: dict, *, diagnostics=None, previous=None):
    """PowerShell 只提供安装默认值。已有的用户数据始终由严格 JSON 解析器读取。"""
    changes = []
    for key, filename in (("mcpServers", "mcp.json"), ("packages", "settings.json")):
        if key not in defaults:
            continue
        path = agent / filename
        original = read_target(path)
        raw = original.decode("utf-8-sig") if original is not None else "{}"
        if key == "mcpServers":
            current = parse_config(raw)
            names = tuple(n for n in defaults[key] if n not in ADD_IF_ABSENT)
            updated, _ = merge(current, defaults, None, previous=previous,
                               managed=names, diagnostics=diagnostics)
        else:
            current = parse_object(raw)
            if any(k.casefold() == key and k != key for k in current):
                raise ValueError(f"{filename} 字段大小写冲突")
            updated = merge_packages(current, defaults[key], agent=agent, diagnostics=diagnostics)
        if updated is not current:
            payload = json.dumps(updated, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
            changes.append((path, original, payload))
    return changes


def apply_pi_files(changes, backup_dir: Path):
    # 两份配置都校验成功、旧文件与本次安装备份一致后才开始替换。
    for path, original, _ in changes:
        if read_target(backup_dir / path.name) != original:
            raise OSError(f"{path.name} 与本次备份不一致，请重试")
    written = []
    try:
        for path, original, payload in changes:
            write_json(path, payload, original, backup=False)
            written.append((path, original, payload))
    except OSError:
        for path, original, payload in reversed(written):
            if read_target(path) != payload:
                raise OSError(f"{path.name} 已被其他程序修改，请核对备份")
            if original is None:
                path.unlink()
            else:
                write_json(path, original, payload, backup=False)
        raise


def protect_pi(argv) -> int:
    parser = argparse.ArgumentParser(description="校验 Pi 配置；指定本次备份目录后才写入")
    parser.add_argument("agent", type=Path)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--baseline", type=Path,
                        help="上一次安装写入的默认值；用于核验“我们自己的旧条目”允许升级")
    args = parser.parse_args(argv)
    try:
        defaults = parse_config(sys.stdin.buffer.read().decode("utf-8-sig"), template=True)
        baseline = args.baseline
        if baseline is None and os.environ.get('SEEP_MCP_BASELINE'):
            baseline = Path(os.environ['SEEP_MCP_BASELINE'])
        previous = load_template(baseline, {}) if baseline and baseline.is_file() else None
        diagnostics = []
        changes = plan_pi_files(args.agent, defaults, diagnostics=diagnostics, previous=previous)
        for message in diagnostics:
            print(f"[WARN] {message}", file=sys.stderr)
        if args.backup_dir is not None:
            apply_pi_files(changes, args.backup_dir)
    except (ValueError, RecursionError, OSError) as exc:
        print(f"[ERROR] Pi 配置保护：{exc}", file=sys.stderr)
        return 1
    print("OK")
    return 0


def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["protect-pi"]:
        return protect_pi(argv[1:])
    default_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description="Seep mcp.json \u5b89\u5168\u589e\u91cf\u5408\u5e76\u5668")
    ap.add_argument("--root", default=default_root, help="\u5de5\u4f5c\u53f0\u6839\u76ee\u5f55")
    ap.add_argument("--template", default=None, help="\u9ed8\u8ba4 <root>/Tool/mcp/mcp.json.template")
    ap.add_argument("--previous-template", help="用于核验已有启动配置的旧模板（路径占位符须已展开）")
    ap.add_argument("--target", help="默认按 SEEP_AGENT_DIR、PI_CODING_AGENT_DIR、~/.pi/agent 选择 mcp.json")
    ap.add_argument("--python", default=sys.executable, help="seep MCP \u4f7f\u7528\u7684\u89e3\u91ca\u5668\u7edd\u5bf9\u8def\u5f84")
    ap.add_argument("--ida-root", default=os.environ.get("SEEP_IDA_ROOT"), help="指定后才合并 ida 条目")
    ap.add_argument("--ida-python", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--force", action="store_true", help="仅重建 UTF-8 JSON 语法损坏的目标，必须备份")
    ap.add_argument("--json", action="store_true", help="\u8f93\u51fa\u673a\u5668\u53ef\u8bfb\u7ed3\u679c")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root).replace("\\", "/").rstrip("/")
    template_path = args.template or os.path.join(root, "Tool", "mcp", "mcp.json.template")
    if not os.path.isfile(template_path):
        print("[ERROR] \u6a21\u677f\u4e0d\u5b58\u5728: %s" % template_path, file=sys.stderr)
        return 2

    # 关键：所有路径类占位符都要先归一化为正斜杠。
    # 直接塞 "D:\Tool\...\python.exe" 进 JSON 字符串会产生 \T 这种非法转义，
    # json.loads 直接抛 "Invalid \escape"。Python 在 Windows 上同样接受正斜杠。
    def posix(p):
        return p.replace("\\", "/") if p else p

    subs = {
        "<SEEP_ROOT>": root,
        "<SEEP_PYTHON>": posix(args.python),
    }
    if args.ida_root:
        ida_root = os.path.abspath(args.ida_root).replace("\\", "/").rstrip("/")
        subs["<IDA_ROOT>"] = ida_root
        ida_py = args.ida_python or os.path.join(ida_root, "python311", "python.exe")
        subs["<IDA_PYTHON>"] = posix(ida_py)

    try:
        if args.target is None:
            args.target = default_target()
        target = Path(args.target)
    except ValueError as exc:
        ap.error(str(exc))
    try:
        template = load_template(template_path, subs)
        previous = None
        if args.previous_template:
            if target.exists() and target.samefile(args.previous_template):
                raise ValueError("目标文件不能作为旧模板")
            previous = load_template(args.previous_template, {})
    except (OSError, ValueError, RecursionError) as exc:
        print("[ERROR] 模板解析失败: %s" % exc, file=sys.stderr)
        return 2

    try:
        original = read_target(target)
    except OSError as exc:
        print("[ERROR] 读取目标失败: %s" % exc, file=sys.stderr)
        return 2

    try:
        existing = {"mcpServers": {}}
        rebuild = False
        if original is not None:
            raw = original.decode("utf-8-sig")
            if "\x00" in raw:
                raise ValueError("目标含 NUL 字节，请检查编码")
            try:
                existing = parse_config(raw)
            except json.JSONDecodeError:
                if not args.force or args.no_backup:
                    raise ValueError("JSON 语法损坏，重建需 --force 且必须备份")
                rebuild = True
                print("[WARN] JSON 语法损坏，已指定 --force 重建", file=sys.stderr)
        diagnostics = []
        merged, summary = merge(existing, template, args.ida_root, previous, diagnostics=diagnostics)
        for message in diagnostics:
            print(f"[WARN] {message}", file=sys.stderr)
        payload = json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        unchanged = not rebuild and not summary["added"] and not summary["updated"]
    except (ValueError, RecursionError) as exc:
        print("[ERROR] %s" % exc, file=sys.stderr)
        return 1

    backup_path = None
    if not args.dry_run and not unchanged:
        try:
            backup_path = write_json(target, payload, original, not args.no_backup)
        except OSError as exc:
            print("[ERROR] 备份或写入失败: %s" % exc, file=sys.stderr)
            return 2

    if args.json:
        print(json.dumps({
            "target": args.target,
            "unchanged": unchanged,
            "backup": backup_path,
            "added": summary["added"],
            "updated": summary["updated"],
            "preserved": summary["preserved"],
            "keys": sorted(merged.get("mcpServers", {}).keys()),
        }, ensure_ascii=False))
        return 0

    print("  target   : %s" % args.target)
    if backup_path:
        print("  backup   : %s" % backup_path)
    if unchanged:
        print("  result   : \u672a\u53d8\u5316\uff08\u5185\u5bb9\u4e00\u81f4\uff0c\u672a\u5199\u76d8\uff09")
    else:
        print("  result   : %s" % ("DRY-RUN \u9884\u89c8" if args.dry_run else "\u5df2\u5199\u5165"))
    print("  added    : %s" % (", ".join(summary["added"]) or "\u2014"))
    print("  updated  : %s" % (", ".join(summary["updated"]) or "\u2014"))
    print("  preserved: %s" % (", ".join(summary["preserved"]) or "\u2014"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
