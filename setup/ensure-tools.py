#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Install the free tools this workbench expects, from whitelisted sources, into SEEP_TOOLS_DIR.

Reads setup/tool-registry.json, resolves what is missing (env -> candidates -> bundled -> PATH),
and for tools whose `license` is `free` and whose `install.how` is one of
winget / npm / pip / dotnet-tool / github-release, runs the declared command.

    python setup/ensure-tools.py --missing            # 预览将执行什么（默认不装）
    python setup/ensure-tools.py --missing --apply    # 真的装
    python setup/ensure-tools.py --id webcrack --apply
    python setup/ensure-tools.py --tag js --apply

装完统一做三件事：复查是否真的可用 ->（可选）扫描工具目录登记进库存 -> 输出回执。
付费或来源非白名单的条目只报告，不尝试安装。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOW = ('winget', 'npm', 'pip', 'dotnet-tool', 'github-release')


def load_checker():
    import importlib.util
    path = os.path.join(REPO, 'setup', 'check-requirements.py')
    spec = importlib.util.spec_from_file_location('check_requirements', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_program(name):
    """Windows: npm/yarn 之类没有 .exe，只有 .cmd；shutil.which 可能先命中 bash 脚本。"""
    if os.name == 'nt':
        for suffix in ('.cmd', '.exe', '.bat', ''):
            found = shutil.which(name + suffix)
            if found:
                return found
    return shutil.which(name)


def run(cmd, timeout=900, cwd=None):
    # Windows 上 npm 是 .cmd，CreateProcess 不能直接执行，需要经 cmd /c。
    if isinstance(cmd, list) and cmd:
        found = resolve_program(cmd[0])
        if found:
            cmd = [found, *cmd[1:]]
        if os.name == 'nt' and cmd[0].lower().endswith(('.cmd', '.bat')):
            cmd = ['cmd', '/c', *cmd]
    try:
        proc = subprocess.run(cmd, cwd=cwd, timeout=timeout, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, shell=isinstance(cmd, str))
    except FileNotFoundError:
        return 127, 'not found: ' + (cmd[0] if isinstance(cmd, list) else cmd)
    except subprocess.TimeoutExpired:
        return 124, 'timeout'
    return proc.returncode, proc.stdout.decode('utf-8', 'replace')[-800:]


def download_release(entry, tools_dir):
    import urllib.request
    import zipfile
    url = (entry.get('install') or {}).get('url')
    if not url:
        return 1, 'no url'
    target = os.path.join(tools_dir, entry['id'])
    os.makedirs(target, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, 'asset.zip')
        try:
            urllib.request.urlretrieve(url, archive)
        except Exception as exc:  # noqa: BLE001 - report and stop
            return 1, 'download failed: %s' % exc
        sha = (entry.get('install') or {}).get('sha256')
        if sha:
            import hashlib
            digest = hashlib.sha256(open(archive, 'rb').read()).hexdigest()
            if digest.lower() != sha.lower():
                return 1, 'sha256 mismatch'
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(target)
        else:
            return 1, 'asset is not a zip; 手动放置'
    return 0, 'extracted to ' + target


def _tools_default():
    """优先级：环境变量 → 部署仓指针 .seep-tools-dir → 平台默认。"""
    env = os.environ.get('SEEP_TOOLS_DIR')
    if env:
        return env
    for root in (REPO, os.path.dirname(os.path.abspath(__file__))):
        p = os.path.join(root, '.seep-tools-dir')
        if os.path.isfile(p):
            value = open(p, encoding='utf-8-sig').read().strip()
            if value:
                return value
    return 'D:/Tools' if os.name == 'nt' else os.path.expanduser('~/tools')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', default=REPO)
    ap.add_argument('--tools-dir', default=_tools_default())
    ap.add_argument('--agent', default=os.environ.get('SEEP_AGENT_DIR') or (
        os.path.join(os.environ.get('USERPROFILE', os.path.expanduser('~')), '.pi', 'agent')))
    ap.add_argument('--missing', action='store_true', help='处理所有缺失的免费工具')
    ap.add_argument('--id', action='append', default=[], help='只处理指定 id（可重复）')
    ap.add_argument('--tag', action='append', default=[], help='只处理带这些 tag 的工具')
    ap.add_argument('--apply', action='store_true', help='真正执行安装（默认只预览）')
    ap.add_argument('--scan', action='store_true', help='装完扫描工具目录并登记库存（默认不扫，避免把 node_modules 等噪声带进清单）')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)

    checker = load_checker()
    registry = json.load(open(os.path.join(args.repo, 'setup', 'tool-registry.json'), encoding='utf-8'))
    rows = []
    for tool in registry.get('tools', []):
        found, _ = checker.resolve(tool, args.tools_dir)
        if found:
            continue
        how = (tool.get('install') or {}).get('how')
        tags = set(tool.get('tags') or [])
        wanted = (args.missing and tool.get('license') == 'free' and how in HOW) \
            or tool.get('id') in args.id \
            or (args.tag and tags & set(args.tag))
        if not wanted:
            continue
        rows.append({'tool': tool, 'how': how, 'install': tool.get('install') or {}})

    results = []
    for row in rows:
        tool, how, install = row['tool'], row['how'], row['install']
        if tool.get('license') != 'free' or how not in HOW:
            results.append({'id': tool['id'], 'status': 'skipped', 'note': '付费或来源未登记'})
            continue
        lip = tool['id']
        if how == 'winget':
            cmd = ['winget', 'install', '--id', install.get('wingetId') or install.get('pkg') or '',
                   '-e', '--accept-package-agreements', '--accept-source-agreements', '--silent']
        elif how == 'npm':
            cmd = ['npm', 'install', '-g', install.get('pkg') or tool['id']]
        elif how == 'pip':
            cmd = [sys.executable, '-m', 'pip', 'install', install.get('pkg') or tool['id']]
        elif how == 'dotnet-tool':
            cmd = (install.get('cmd') or '').split() or ['dotnet', 'tool', 'install', '-g', tool['id']]
        else:
            cmd = None
        if not args.apply:
            results.append({'id': lip, 'status': 'plan', 'command': cmd or install.get('url')})
            continue
        if how == 'github-release':
            code, out = download_release(tool, args.tools_dir)
        elif cmd:
            try:
                code, out = run(cmd)
            except Exception as exc:  # noqa: BLE001
                code, out = 1, str(exc)
        else:
            code, out = 1, 'unknown install method'
        found, _ = checker.resolve(tool, args.tools_dir)
        results.append({'id': lip, 'status': 'installed' if (code == 0 and found) else 'failed',
                        'code': code, 'output': out, 'path': found})

    if args.apply and args.scan and any(r['status'] == 'installed' for r in results):
        inventory = os.path.join(args.agent, 'seep-inventory', 'tool_inventory.py')
        if os.path.isfile(inventory):
            code, out = run([sys.executable, '-I', inventory, '--data-root', args.agent,
                             'scan', args.tools_dir])
            results.append({'id': '<inventory>', 'status': 'scanned' if code == 0 else 'scan_failed',
                            'code': code, 'output': out[-400:]})

    if args.json:
        print(json.dumps({'tools_dir': args.tools_dir, 'results': results}, ensure_ascii=False, indent=2))
    else:
        for row in results:
            extra = row.get('command') or row.get('path') or ''
            print('%-6s %-22s %s' % (row['status'], row['id'], extra))
        if any(r['status'] == 'failed' for r in results):
            print('\n有安装失败的条目；它们仍留在缺件清单，下次可重试。')
    return 1 if any(r['status'] == 'failed' for r in results) else 0


if __name__ == '__main__':
    sys.exit(main())
