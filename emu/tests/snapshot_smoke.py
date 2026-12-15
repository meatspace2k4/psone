#!/usr/bin/env python3
"""Snapshot/rewind smoke test against a running headless emulator (PSX_DEBUG_PORT=<port>).
Save at a field, run on, rewind, and check the machine is back at the saved field with identical RAM;
then run on again and check the result is deterministic. usage: snapshot_smoke.py <port>"""
import json
import socket
import sys
import time

port = int(sys.argv[1])


class C:
    def __init__(self):
        for _ in range(200):
            try:
                self.f = socket.create_connection(('127.0.0.1', port)).makefile('rw')
                break
            except OSError:
                time.sleep(0.05)
        self.n = 0

    def req(self, **o):
        self.n += 1
        o['id'] = self.n
        self.f.write(json.dumps(o) + '\n')
        self.f.flush()
        while True:
            line = self.f.readline()
            if not line:
                return None
            j = json.loads(line)
            if j.get('id') == o['id']:
                return j

    def wait_stop(self):
        while True:
            j = json.loads(self.f.readline())
            if j.get('event') == 'stopped':
                return j


def check(c, msg):
    print(('PASS ' if c else 'FAIL ') + msg, flush=True)
    if not c:
        sys.exit(1)


a = C()
a.req(cmd='pause'); a.wait_stop()
a.req(cmd='step_fields', fields=200); a.wait_stop()
r0 = a.req(cmd='regs')
mem0 = a.req(cmd='mem', addr='80010000', len=4096)['hex']
s = a.req(cmd='snapshot_save', label='smoke')
check(s['ok'], f'snapshot {s["snapshot"]["id"]} saved at field {s["snapshot"]["field"]}')
a.req(cmd='step_fields', fields=120); a.wait_stop()
r1 = a.req(cmd='regs')
mem1 = a.req(cmd='mem', addr='80010000', len=4096)['hex']
check(r1['field'] == r0['field'] + 120, f'ran on to field {r1["field"]}')
r = a.req(cmd='snapshot_load', snapshot=s['snapshot']['id'])
check(r and r.get('reconnect'), 'rewind accepted')
b = C()
time.sleep(0.2)
r2 = b.req(cmd='regs')
check(r2['field'] == r0['field'] and r2['pc'] == r0['pc'] and r2['stopped'],
      f'after rewind: field {r2["field"]} pc {r2["pc"]} (saved {r0["field"]} {r0["pc"]}), stopped')
check(b.req(cmd='mem', addr='80010000', len=4096)['hex'] == mem0, 'RAM identical to the snapshot')
b.req(cmd='step_fields', fields=120); b.wait_stop()
r3 = b.req(cmd='regs')
check(r3['field'] == r1['field'] and r3['pc'] == r1['pc']
      and b.req(cmd='mem', addr='80010000', len=4096)['hex'] == mem1, 'replay is deterministic (same PC and RAM)')
check(len(b.req(cmd='snapshot_list')['snapshots']) == 1, 'snapshot still listed and reusable')
print('RESULT PASS')
