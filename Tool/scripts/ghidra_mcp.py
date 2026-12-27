#!/usr/bin/env python3
"""按目标启动 Ghidra MCP（pyghidra-mcp，stdio）。

目标路径来自（按顺序）：
  1) 命令行参数：ghidra_mcp.py <binary>
  2) 环境变量 SEEP_GHIDRA_TARGET
  3) 固定文件 <SEEP_TOOLS_DIR>/ghidra_target.txt

用法（Bot/人工）：
  1. 把目标路径写进 ghidra_target.txt（或设 SEEP_GHIDRA_TARGET）
  2. 新开一个会话（MCP 在会话启动时握手）
"""
import os
import sys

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


def target():
    if len(sys.argv) > 1:
        return sys.argv[1]
    env = os.environ.get('SEEP_GHIDRA_TARGET')
    if env:
        return env
    pointer = os.path.join(TOOLS, 'ghidra_target.txt')
    if os.path.isfile(pointer):
        value = open(pointer, encoding='utf-8-sig').read().strip()
        if value:
            return value
    return None


path = target()
if not path or not os.path.exists(path):
    sys.stderr.write('ghidra-mcp: 未找到目标。请用参数、SEEP_GHIDRA_TARGET，或把路径写进 %s\n'
                     % os.path.join(TOOLS, 'ghidra_target.txt'))
    raise SystemExit(2)

os.environ.setdefault('GHIDRA_INSTALL_DIR', 'D:/Tools/Ghidra')
import hashlib
stat = os.stat(path)
key = hashlib.sha256(('%s|%d|%d' % (os.path.abspath(path), stat.st_size, int(stat.st_mtime))).encode()).hexdigest()[:10]
name = os.path.splitext(os.path.basename(path))[0] + '_' + key
project = os.path.join(TOOLS, 'ghidra-projects', name)
os.makedirs(project, exist_ok=True)
os.execv(sys.executable, [sys.executable, '-m', 'pyghidra_mcp', '--transport', 'stdio',
                          '--project-path', project, path])
