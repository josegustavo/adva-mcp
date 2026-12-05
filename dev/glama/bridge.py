#!/usr/bin/env python3
"""stdio MCP for Glama's checks: starts Postgres and Odoo (see setup.sh), then sends each
JSON-RPC line from stdin to the module's HTTP endpoint and prints the answer on stdout."""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

URL = 'http://127.0.0.1:8069/adva_mcp'
ADDONS = '/usr/lib/python3/dist-packages/odoo/addons,/app'
KEY = open('/app/.glama_key').read().strip()


def start():
    subprocess.run(['service', 'postgresql', 'start'], check=True, stdout=subprocess.DEVNULL)
    log = open('/tmp/odoo.log', 'ab')
    subprocess.Popen(['runuser', '-u', 'odoo', '--', 'odoo', '-d', 'glama', '--db-filter', '^glama$',
                      '--addons-path', ADDONS, '--http-interface', '127.0.0.1'], stdout=log, stderr=log)
    for _ in range(180):
        try:
            urllib.request.urlopen('http://127.0.0.1:8069/web/health', timeout=2)
            return
        except OSError:
            time.sleep(1)
    sys.exit('Odoo did not start, see /tmp/odoo.log')


def relay(line):
    req = urllib.request.Request(URL, data=line.encode(), headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + KEY})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        return e.read()


def main():
    start()
    for line in sys.stdin:
        if not line.strip():
            continue
        out = relay(line)
        try:
            json.loads(out)
        except ValueError:  # notifications (202, empty) and non-JSON errors
            msg = json.loads(line)
            if 'id' not in msg:
                continue
            out = json.dumps({'jsonrpc': '2.0', 'id': msg['id'],
                              'error': {'code': -32603, 'message': out.decode(errors='replace')[:200]}}).encode()
        sys.stdout.write(out.decode() + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
