#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JS 反混淆流水线：美化 -> 解包/还原 -> 报告。

顺序固定（按社区实测）：
1. js-beautify   先美化，便于定位
2. webcrack      解 obfuscator.io / webpack 打包，输出 unpacked/ 目录
3. restringer    仍卡住时用（Node VM 沙箱执行求值）
4. deobfuscator  命令行名为 synchrony，补充还原

用法：
    python Tool/scripts/jsdeobf.py <input.js> [--out <dir>]

缺工具时只报告，不自己写解码器：
    python setup/ensure-tools.py --tag js --apply
"""

import argparse
import os
import shutil
import subprocess
import sys


def program(name):
    if os.name == 'nt':
        for suffix in ('.cmd', '.exe', '.bat', ''):
            found = shutil.which(name + suffix)
            if found:
                return found
    return shutil.which(name)


def call(cmd, cwd):
    if os.name == 'nt' and cmd[0].lower().endswith(('.cmd', '.bat')):
        cmd = ['cmd', '/c', *cmd]
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
    return proc.returncode, proc.stdout.decode('utf-8', 'replace')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('input')
    ap.add_argument('--out', default=None)
    args = ap.parse_args(argv)
    src = os.path.abspath(args.input)
    out = os.path.abspath(args.out or os.path.join(os.path.dirname(src), '_deobf'))
    os.makedirs(out, exist_ok=True)

    steps = [
        ('js-beautify', ['js-beautify', '-o', os.path.join(out, 'beautified.js'), src]),
        ('webcrack', ['webcrack', src, '-o', os.path.join(out, 'webcrack')]),
        ('restringer', ['restringer', src, '-o', os.path.join(out, 'restringed.js')]),
        ('synchrony', ['synchrony', src, '-o', os.path.join(out, 'deobfuscated.js')]),
    ]
    report = []
    for name, cmd in steps:
        exe = program(name)
        if not exe:
            report.append((name, 'MISSING', 'python setup/ensure-tools.py --tag js --apply'))
            continue
        try:
            code, output = call([exe, *cmd[1:]], cwd=out)
        except (OSError, subprocess.SubprocessError) as exc:
            report.append((name, 'ERROR', str(exc)))
            continue
        report.append((name, 'OK' if code == 0 else 'FAIL(%d)' % code, output[-300:].strip()))

    for name, state, detail in report:
        print('%-12s %-10s %s' % (name, state, detail.replace('\n', ' ')[:200]))
    missing = [r[0] for r in report if r[1] == 'MISSING']
    if missing:
        print('\n缺: %s' % '、'.join(missing))
    print('产物目录: %s' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
