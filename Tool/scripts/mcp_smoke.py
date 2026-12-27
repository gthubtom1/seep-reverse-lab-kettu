#!/usr/bin/env python3
"""MCP 冒烟测试：启动一个 stdio MCP 服务，发 initialize，等第一条响应。

用法：
    python Tool/scripts/mcp_smoke.py --name ghidra -- D:/EXE/python/python.exe <script>
"""
import argparse
import json
import subprocess
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--name', required=True)
    ap.add_argument('--timeout', type=float, default=90)
    ap.add_argument('command', nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    cmd = args.command
    if cmd and cmd[0] == '--':
        cmd = cmd[1:]
    if not cmd:
        print('%s: FAIL no command' % args.name)
        return 2
    init = json.dumps({
        'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
        'params': {'protocolVersion': '2024-11-05', 'capabilities': {},
                   'clientInfo': {'name': 'smoke', 'version': '1'}}}) + '\n'
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        proc.stdin.write(init)
        proc.stdin.flush()
        line = proc.stdout.readline()
    except OSError as exc:
        print('%s: FAIL %s' % (args.name, exc))
        return 1
    finally:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    if not line:
        print('%s: FAIL no response' % args.name)
        return 1
    try:
        reply = json.loads(line)
    except ValueError:
        print('%s: FAIL bad json: %s' % (args.name, line[:120]))
        return 1
    if 'result' not in reply:
        print('%s: FAIL %s' % (args.name, str(reply.get('error'))[:120]))
        return 1
    info = reply['result'].get('serverInfo', {})
    print('%s: OK %s %s' % (args.name, info.get('name', '?'), info.get('version', '')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
