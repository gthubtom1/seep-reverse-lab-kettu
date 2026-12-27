#!/usr/bin/env python3
"""MCP 冒烟测试：启动一个 stdio MCP 服务，发 initialize，等第一条响应。

用法：
    python Tool/scripts/mcp_smoke.py --name ghidra -- D:/EXE/python/python.exe <script>
"""
import argparse
import json
import subprocess
import sys
import threading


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
    box = {}

    def reader(stream):
        try:
            box['line'] = stream.readline()
        except Exception:  # 进程被 kill 后管道关闭，读线程异常不应污染 stderr
            box['line'] = ''

    proc = None
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True,
                                encoding='utf-8', errors='replace')
        proc.stdin.write(init)
        proc.stdin.flush()
        thread = threading.Thread(target=reader, args=(proc.stdout,), daemon=True)
        thread.start()
        thread.join(args.timeout)
        if thread.is_alive():
            print('%s: FAIL timeout after %ss' % (args.name, args.timeout))
            return 1
    except OSError as exc:
        print('%s: FAIL %s' % (args.name, exc))
        return 1
    finally:
        if proc is not None:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    line = box.get('line') or ''
    if not line:
        print('%s: FAIL no response' % args.name)
        return 1
    try:
        reply = json.loads(line)
    except ValueError:
        print('%s: FAIL bad json: %s' % (args.name, line[:120]))
        return 1
    if reply.get('id') != 1:
        print('%s: FAIL unexpected id %r' % (args.name, reply.get('id')))
        return 1
    result = reply.get('result')
    if not isinstance(result, dict) or not result:
        print('%s: FAIL %s' % (args.name, str(reply.get('error'))[:120]))
        return 1
    info = result.get('serverInfo', {}) or {}
    print('%s: OK %s %s' % (args.name, info.get('name', '?'), info.get('version', '')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
