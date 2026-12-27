#!/usr/bin/env python3
"""启动 x64dbg（可带目标）并等待它的 MCP 端口就绪。

为什么需要它：x64dbg 的 MCP 是“插件内置服务器”，只能随 x64dbg 一起启动；
手机远程操作时没人去点图标，所以由 Agent 调这个脚本把调试器拉起来。

用法：
    python Tool/scripts/x64dbg_start.py                 # 只启动（不加载目标）
    python Tool/scripts/x64dbg_start.py --target <exe>  # 启动并加载目标
    python Tool/scripts/x64dbg_start.py --x32 --target <exe>

环境：
    SEEP_TOOLS_DIR        工具仓（默认 D:/Tools）
    X64DBG_MCP_TOKEN      x64dbg 插件配置里的 AuthToken；缺省时从 mcp_config.json 读
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time

def _repo_pointer():
    """部署仓内的 .seep-tools-dir（安装器写入；不写用户环境变量）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    for root in (os.path.abspath(os.path.join(here, '..', '..')),
                 os.path.abspath(os.path.join(here, '..'))):
        p = os.path.join(root, '.seep-tools-dir')
        if os.path.isfile(p):
            value = open(p, encoding='utf-8-sig').read().strip()
            if value and os.path.isdir(value):
                return value
    return None


_env_tools = os.environ.get('SEEP_TOOLS_DIR')
# 宿主进程可能带着过期的环境变量（例如安装器测试留下的临时目录）启动；
# 指向不存在的目录时回退到默认工具仓，避免 MCP 直接连不上。
TOOLS = _env_tools if (_env_tools and os.path.isdir(_env_tools)) else \
    ('D:/Tools' if os.name == 'nt' else os.path.expanduser('~/tools'))
ROOT = os.path.join(TOOLS, 'x64dbg', 'release')


def config_path(bit):
    return os.path.join(ROOT, bit, 'mcp_config.json')


def read_config(bit):
    try:
        return json.load(open(config_path(bit), encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


def port_open(port, host='127.0.0.1', timeout=1.0):
    with socket.socket() as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--target', default=os.environ.get('SEEP_X64DBG_TARGET'))
    ap.add_argument('--x32', action='store_true')
    ap.add_argument('--wait', type=int, default=90)
    ap.add_argument('--minimize', action='store_true', default=True)
    args = ap.parse_args(argv)

    bit = 'x32' if args.x32 else 'x64'
    exe = os.path.join(ROOT, bit, 'x32dbg.exe' if args.x32 else 'x64dbg.exe')
    if not os.path.isfile(exe):
        print(json.dumps({'ok': False, 'error': 'x64dbg not found: ' + exe}, ensure_ascii=False))
        return 2

    conf = read_config(bit)
    port = int(conf.get('Port') or 9094)
    if port_open(port):
        print(json.dumps({'ok': True, 'already_running': True, 'port': port}, ensure_ascii=False))
        return 0

    cmd = [exe, args.target] if args.target else [exe]
    creation = 0x00000008 if os.name == 'nt' else 0  # DETACHED_PROCESS
    try:
        subprocess.Popen(cmd, cwd=os.path.dirname(exe), creationflags=creation,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 1

    deadline = time.time() + max(1, args.wait)
    while time.time() < deadline:
        if port_open(port):
            print(json.dumps({'ok': True, 'started': True, 'port': port,
                              'target': args.target}, ensure_ascii=False))
            return 0
        time.sleep(1)
    print(json.dumps({'ok': False, 'error': 'port %d not ready in %ds' % (port, args.wait),
                      'target': args.target}, ensure_ascii=False))
    return 3


if __name__ == '__main__':
    sys.exit(main())
