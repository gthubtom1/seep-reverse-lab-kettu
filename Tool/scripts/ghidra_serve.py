#!/usr/bin/env python3
"""启动 pyghidra-mcp 的 HTTP 服务（常驻），并等待端点就绪。

为什么用 HTTP 常驻：Kettu 启动 stdio 服务时会等 initialize 响应；Ghidra 首次
导入/分析要十几秒，容易被判成 "server exited"。改成常驻 + 代理后，客户端连的
是一个已经在跑的端点，无需等待 JVM 启动。

用法：
    python Tool/scripts/ghidra_serve.py [--target <bin>] [--port 8000]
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


def _candidates():
    env = os.environ.get('SEEP_TOOLS_DIR')
    default = 'D:/Tools' if os.name == 'nt' else os.path.expanduser('~/tools')
    return [d for d in (env, _repo_pointer(), default) if d]


def tool_file(name):
    for d in _candidates():
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def target(explicit):
    if explicit:
        return explicit
    env = os.environ.get('SEEP_GHIDRA_TARGET')
    if env:
        return env
    pointer = tool_file('ghidra_target.txt')
    if pointer:
        value = open(pointer, encoding='utf-8-sig').read().strip()
        if value:
            return value
    return None


def port_open(port):
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(('127.0.0.1', port)) == 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--target', default=None)
    ap.add_argument('--port', type=int, default=8000)
    ap.add_argument('--wait', type=int, default=120)
    args = ap.parse_args(argv)

    path = target(args.target)
    import hashlib
    key = hashlib.sha256(('%s' % os.path.abspath(path)).encode()).hexdigest()[:8] if path else 'none'
    port = args.port + (int(key, 16) % 200 if path else 0)
    project = os.path.join(TOOLS, 'ghidra-projects', 'server_%s' % key)
    os.makedirs(project, exist_ok=True)
    if port_open(port):
        print(json.dumps({'ok': True, 'already_running': True, 'port': port, 'url': 'http://127.0.0.1:%d/mcp' % port}))
        return 0
    if not path or not os.path.exists(path):
        print(json.dumps({'ok': False, 'error': 'no target (set ghidra_target.txt)'}))
        return 2
    os.environ.setdefault('GHIDRA_INSTALL_DIR', 'D:/Tools/Ghidra')
    cmd = [sys.executable, '-m', 'pyghidra_mcp', '--transport', 'streamable-http',
           '--port', str(port), '--project-path', project, path]
    creation = 0x00000008 if os.name == 'nt' else 0
    # Windows 控制台默认 GBK；提示词/元数据里出现 © 之类字符会把服务进程打挂。
    child_env = dict(os.environ)
    child_env['PYTHONIOENCODING'] = 'utf-8'
    child_env['PYTHONUTF8'] = '1'
    subprocess.Popen(cmd, cwd=project, env=child_env, creationflags=creation,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + max(1, args.wait)
    while time.time() < deadline:
        if port_open(port):
            print(json.dumps({'ok': True, 'started': True, 'port': port,
                              'url': 'http://127.0.0.1:%d/mcp' % port, 'target': path}))
            return 0
        time.sleep(1)
    print(json.dumps({'ok': False, 'error': 'port %d not ready' % args.port}))
    return 3


if __name__ == '__main__':
    sys.exit(main())
