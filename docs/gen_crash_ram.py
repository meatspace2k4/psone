#!/usr/bin/env python3
"""Generate docs/crash_ram.md from docs/crash_ram.json (the only place findings are recorded)."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
reg = json.load(open(os.path.join(HERE, 'crash_ram.json')))

out = ['# Crash Bandicoot (SCUS-94900) RAM map', '',
       '> Generated from `docs/crash_ram.json` by `docs/gen_crash_ram.py`. Edit the JSON, not this file.', '',
       reg['method'], '',
       'Status: **confirmed** fields are the only ones `read_state` uses. **lead**: recorded, not used. '
       '**open**: not found. **corrected**: was wrong, kept for history.', '']
for title, kind in (('Globals', 'global'), ('Player object (offset from the pointer at 0x800566b4)', 'player'),
                    ('Any GOOL object (offset from an object in the object table)', 'object'),
                    ('GOOL code entry (offset from the pointer at object +0x20)', 'entry'),
                    ('Spawn record (offset from the pointer at object +0x110)', 'spawn'),
                    ('Not located', None)):
    rows = [(n, f) for n, f in reg['fields'].items()
            if (f.get('where') or {}).get(kind) is not None or (kind is None and not f.get('where'))]
    if not rows:
        continue
    out += [f'## {title}', '', '| Field | Where | Read as | Status | Evidence |', '|---|---|---|---|---|']
    for n, f in rows:
        w = f.get('where') or {}
        rel = [k for k in ('player', 'object', 'entry', 'spawn') if k in w]
        where = f'`0x{w["global"]}`' if 'global' in w else f'`+0x{w[rel[0]]}`' if rel else '-'
        if f.get('also'):
            where += ' (also ' + ', '.join(f'`0x{a}`' for a in f['also']) + ')'
        read = f.get('read', '-') + (f' & 0x{f["mask"]}' if 'mask' in f else '') + (f' >> {f["shift"]}' if 'shift' in f else '')
        out.append(f'| {f["label"]} | {where} | {read} | {f["status"]} | {f.get("evidence", "")} |')
    out.append('')
out += ['## Getting to gameplay', '', reg['boot_inputs'], '']
open(os.path.join(HERE, 'crash_ram.md'), 'w').write('\n'.join(out))
print('wrote docs/crash_ram.md')
