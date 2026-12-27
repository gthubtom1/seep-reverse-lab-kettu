#!/usr/bin/env python3
"""x64dbg MCP 的 stdio 代理：把 JSON-RPC 转发给插件的 HTTP 端点，并自动带上 Bearer token。

为什么需要它：插件的 token 存在本地 mcp_config.json 里，而 MCP 客户端的环境变量
不一定能拿到它（换机、重启、不同宿主都会踩坑）。代理直接读配置文件，不依赖环境变量。

端点没起来时会顺手拉起 x64dbg（复用 x64dbg_start.py），所以手机远程也能用。

用法（由 MCP 客户端调用，通常不用手动执行）：
    python Tool/scripts/x64dbg_mcp_proxy.py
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


CONFIG = next((os.path.join(d, 'x64dbg', 'release', 'x64', 'mcp_config.json')
                for d in _candidates()
                if os.path.isfile(os.path.join(d, 'x64dbg', 'release', 'x64', 'mcp_config.json'))),
               os.path.join(TOOLS, 'x64dbg', 'release', 'x64', 'mcp_config.json'))
LAUNCHER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x64dbg_start.py')


def config():
    try:
        return json.load(open(CONFIG, encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


def endpoint():
    conf = config()
    host = conf.get('IpAddress') or '127.0.0.1'
    if host in ('0.0.0.0', '::'):
        host = '127.0.0.1'
    port = int(conf.get('Port') or 9094)
    token = str(conf.get('AuthToken') or '')
    return 'http://%s:%d/' % (host, port), token


def alive(url, token):
    req = urllib.request.Request(url, data=b'{"jsonrpc":"2.0","id":0,"method":"ping"}',
                                 headers={'Content-Type': 'application/json',
                                          'Accept': 'application/json, text/event-stream',
                                          'Authorization': 'Bearer ' + token})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except OSError:
        return False


def ensure_started(url, token):
    if alive(url, token):
        return True
    try:
        subprocess.run([sys.executable, LAUNCHER, '--wait', '90'], timeout=120,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    for _ in range(10):
        if alive(url, token):
            return True
        time.sleep(1)
    return False


def forward(url, token, payload):
    req = urllib.request.Request(url, data=payload,
                                 headers={'Content-Type': 'application/json',
                                          'Accept': 'application/json, text/event-stream',
                                          'Authorization': 'Bearer ' + token})
    with urllib.request.urlopen(req, timeout=600) as resp:
        ctype = resp.headers.get('Content-Type', '')
        body = resp.read().decode('utf-8', 'replace')
    if 'text/event-stream' in ctype:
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

    url, token = endpoint()
    ensure_started(url, token)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            body = forward(url, token, line.encode('utf-8'))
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
