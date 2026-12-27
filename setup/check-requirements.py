#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check the external tools this workbench expects, and print a numbered missing list.

Reads setup/tool-registry.json (the SSOT) and resolves each tool in the declared
order: env -> candidates -> bundled -> PATH. Then prints:

    [序号] id  (免费/付费)  已装?   安装方式 / 目标目录

The list is meant to be answered by the user ("帮我装 1、3、5"), and paid tools are
listed only as instructions — the user downloads them into the fixed tools directory.

Usage:
    python setup/check-requirements.py                 # 打印缺件清单
    python setup/check-requirements.py --json          # 机器可读
    python setup/check-requirements.py --write <path>  # 同时落盘
    python setup/check-requirements.py --strict        # 有必装项缺失时退出 3
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def expand(value, tools_dir):
    if not isinstance(value, str):
        return value
    out = value.replace('{env:SEEP_TOOLS_DIR}', tools_dir)
    # %VAR% 形式
    out = os.path.expandvars(out)
    # {env:NAME} 形式
    while '{env:' in out:
        start = out.index('{env:')
        end = out.index('}', start)
        name = out[start + 5:end]
        out = out[:start] + os.environ.get(name, '') + out[end + 1:]
    return os.path.expanduser(out.replace('/', os.sep))


def fs_path(value):
    return value.replace(os.sep, '/').rstrip('/')


def resolve(tool, tools_dir):
    chain = tool.get('chain') or ['env', 'candidates', 'bundled', 'path']
    for step in chain:
        if step == 'env':
            env = tool.get('env')
            if env and os.environ.get(env):
                value = expand(os.environ[env], tools_dir)
                if os.path.exists(value):
                    return value, 'env:' + env
        elif step == 'candidates':
            for cand in tool.get('candidates') or []:
                value = expand(cand, tools_dir)
                if value and os.path.exists(value):
                    return value, 'candidate'
        elif step == 'bundled':
            for rel in tool.get('bundled') or []:
                value = os.path.join(REPO, rel)
                if os.path.exists(value):
                    return value, 'bundled'
        elif step == 'path':
            for name in tool.get('path_names') or []:
                found = shutil.which(name)
                if found:
                    return found, 'path'
    # python-import 型工具没有可执行文件：用解释器导入一次再判定。
    verify = tool.get('verify') or {}
    if verify.get('kind') == 'python-import' and verify.get('arg'):
        try:
            code = subprocess.run([sys.executable, '-c', 'import ' + verify['arg']],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20).returncode
        except (OSError, subprocess.SubprocessError):
            code = 1
        if code == 0:
            return sys.executable, 'python-import'
    return None, None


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
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--write', default=None)
    ap.add_argument('--strict', action='store_true')
    args = ap.parse_args(argv)

    registry = json.load(open(os.path.join(args.repo, 'setup', 'tool-registry.json'), encoding='utf-8'))
    rows = []
    for tool in registry.get('tools', []):
        found, source = resolve(tool, args.tools_dir)
        rows.append({
            'id': tool.get('id'),
            'kind': tool.get('kind', 'optional'),
            'license': tool.get('license', 'free'),
            'install': tool.get('install') or {},
            'state': 'READY' if found else 'MISSING',
            'path': found,
            'source': source,
            'purpose': tool.get('purpose', ''),
            'fix': tool.get('fix', ''),
        })

    report = {'tools_dir': fs_path(args.tools_dir), 'tools': rows,
              'ready': [r['id'] for r in rows if r['state'] == 'READY'],
              'missing': [r['id'] for r in rows if r['state'] == 'MISSING']}
    if args.write:
        parent = os.path.dirname(os.path.abspath(args.write))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.write, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print('工具目录: %s' % report['tools_dir'])
        print('已找到（可运行性未验证）: %s' % ('、'.join(report['ready']) or '（无）'))
        missing = [r for r in rows if r['state'] == 'MISSING']
        if not missing:
            print('\n✔ 没有缺件。')
        else:
            print('\n缺件清单（共 %d 项；报序号即可）:' % len(missing))
            for index, row in enumerate(missing, 1):
                inst = row['install']
                how = inst.get('cmd') or inst.get('url') or '手动放置'
                tag = '免费' if row['license'] == 'free' else '付费'
                note = inst.get('note') or ''
                print(' %2d. %-12s %s  %s%s' % (index, row['id'], tag, how,
                                                ('  →  ' + note) if note else ''))
            paid = [r for r in missing if r['license'] == 'paid']
            if paid:
                print('\n付费项（自己下载后放进 %s）: %s' % (report['tools_dir'], '、'.join(r['id'] for r in paid)))
            print('\n装好后登记: python -I <agent>/seep-inventory/tool_inventory.py --data-root <agent> scan %s'
                  % report['tools_dir'])
    if args.strict and any(r['state'] == 'MISSING' and r['kind'] == 'core' for r in rows):
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
