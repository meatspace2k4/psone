#!/usr/bin/env python3
"""Smoke test of the emulator debug server with two attached clients.
usage: debug_smoke.py <port>   (the emulator must be running with PSX_DEBUG_PORT=<port>)
Checks: breakpoint stops the machine and the stop event reaches the other client; regs and mem work
while stopped; break_del; instruction step stops again; continue resumes. Exits 1 on any failure."""
import json
import socket
import sys
import time

port = int(sys.argv[1])


def connect():
    for _ in range(100):
        try:
            return socket.create_connection(('127.0.0.1', port))
        except OSError:
            time.sleep(0.05)
    sys.exit('FAIL cannot connect')


class C:
    def __init__(self):
        self.f = connect().makefile('rw')
        self.events = []

    def req(self, **o):
        o.setdefault('id', int(time.time() * 1000) % 100000)
        self.f.write(json.dumps(o) + '\n')
        self.f.flush()
        while True:
            j = json.loads(self.f.readline())
            if 'event' in j:
                self.events.append(j)
                continue
            if j.get('id') == o['id']:
                return j

    def wait_event(self, name):
        for e in self.events:
            if e.get('event') == name:
                self.events.remove(e)
                return e
        while True:
            j = json.loads(self.f.readline())
            if j.get('event') == name:
                return j


def check(cond, msg):
    print(('PASS ' if cond else 'FAIL ') + msg, flush=True)
    if not cond:
        sys.exit(1)


a, b = C(), C()
r = a.req(cmd='break_add', pc='8003f19c')
check(r['ok'] and r['breakpoints'] == ['8003f19c'], 'break_add on the SCE sound step')
e = b.wait_event('stopped')
check(e['reason'] == 'breakpoint' and e['pc'] == '8003f19c', f'other client saw the stop at field {e["field"]}')
r = b.req(cmd='regs')
check(r['pc'] == '8003f19c' and r['stopped'], f'regs while stopped (ra={r["gpr"]["ra"]})')
r = a.req(cmd='mem', addr='8003f19c', len=4)
check(r['hex'] == 'd8ffbd27', f'mem reads the instruction at the breakpoint (bytes {r["hex"]}, little-endian '
                               f'word 27bdffd8 = addiu sp,sp,-0x28)')
check(a.req(cmd='break_del', pc='8003f19c')['breakpoints'] == [], 'break_del')
check(b.req(cmd='step', insns=3)['ok'], 'step 3 instructions')
e = b.wait_event('stopped')
check(e['reason'] == 'step' and e['pc'] != '8003f19c', f'stopped after stepping at {e["pc"]}')
check(a.req(cmd='continue')['ok'], 'continue')
r = a.req(cmd='hello')
check(not r['stopped'], 'machine running again')
print('RESULT PASS')
