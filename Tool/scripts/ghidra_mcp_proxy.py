#!/usr/bin/env python3
"""Ghidra MCP 的 stdio 代理：转发到常驻的 pyghidra-mcp HTTP 端点，端点没起时自动拉起。

用法（MCP 客户端调用）：
    python Tool/scripts/ghidra_mcp_proxy.py
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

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
HERE = os.path.dirname(os.path.abspath(__file__))
SERVE = os.path.join(HERE, 'ghidra_serve.py')
BASE_PORT = int(os.environ.get('SEEP_GHIDRA_MCP_PORT') or 8000)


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


def target_path():
    env = os.environ.get('SEEP_GHIDRA_TARGET')
    if env:
        return env
    pointer = tool_file('ghidra_target.txt')
    if pointer:
        return open(pointer, encoding='utf-8-sig').read().strip()
    return None


def current_port():
    import hashlib
    path = target_path()
    if not path:
        return BASE_PORT
    key = hashlib.sha256(os.path.abspath(path).encode()).hexdigest()[:8]
    return BASE_PORT + int(key, 16) % 200


URL = 'http://127.0.0.1:%d/mcp' % current_port()
HEADERS = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}


def alive():
    req = urllib.request.Request(URL, data=b'{"jsonrpc":"2.0","id":0,"method":"ping"}', headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except OSError:
        return False


def ensure():
    if alive():
        return True
    try:
        subprocess.run([sys.executable, SERVE, '--port', str(BASE_PORT), '--wait', '120'],
                       timeout=150, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    for _ in range(15):
        if alive():
            return True
        time.sleep(1)
    return False


SESSION = {}


def forward(payload):
    headers = dict(HEADERS)
    if SESSION.get('id'):
        headers['Mcp-Session-Id'] = SESSION['id']
    req = urllib.request.Request(URL, data=payload, headers=headers)
    with urllib.request.urlopen(req, timeout=600) as resp:
        sid = resp.headers.get('Mcp-Session-Id')
        if sid:
            SESSION['id'] = sid
        ctype = resp.headers.get('Content-Type', '')
        body = resp.read().decode('utf-8', 'replace')
    if 'text/event-stream' in ctype or body.lstrip().startswith('event:'):
        data = [line[5:].strip() for line in body.splitlines() if line.startswith('data:')]
        body = data[-1] if data else ''
    return body


def main():
    # MCP stdio 以 UTF-8 传输；Windows 控制台默认 GBK，会因 © 等字符写失败。
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

    ensure()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            body = forward(line.encode('utf-8'))
        except urllib.error.HTTPError as exc:
            body = json.dumps({'jsonrpc': '2.0', 'id': None,
                               'error': {'code': -32000, 'message': 'HTTP %d: %s' % (exc.code, exc.reason)}})
        except (urllib.error.URLError, OSError) as exc:
            body = json.dumps({'jsonrpc': '2.0', 'id': None,
                               'error': {'code': -32000, 'message': str(exc)}})
        if body:
            sys.stdout.write(body.strip() + '\n')
            sys.stdout.flush()


if __name__ == '__main__':
    main()
