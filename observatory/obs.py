"""Publish an automation run to the observatory bus (text and data; the dashboard is for humans).

    import sys; sys.path.insert(0, '/Users/johusha/Developer/psone/observatory')
    import obs
    s = obs.Session('benchmark', 'level1 render')      # creates bus/<id>/, meta.json
    env['PSX_OBS'] = s.dir                             # the emulator publishes frames/status/debug port there
    s.emit('checkpoint', 'Reached the title menu', name='title', ok=True, field=3150)

Every event is one JSON line in bus/<id>/events.jsonl:
    {"t": unix time, "kind": "<kind>", "text": "<one human-readable sentence>", ...any data}
Kinds already shown by dashboard.json: emu, checkpoint, fps, decision, jev, fail, result, note.
New kinds need no registration: emit them and add a panel to dashboard.json if humans should see them.
"""
import json
import os
import time

BUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bus')


class Session:
    def __init__(self, kind, title, **meta):
        os.makedirs(BUS, exist_ok=True)
        sid = time.strftime('%Y%m%d-%H%M%S') + f'-{kind}-{os.getpid()}'
        self.id = sid
        self.dir = os.path.join(BUS, sid)
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, 'meta.json'), 'w') as f:
            json.dump(dict(id=sid, kind=kind, title=title, pid=os.getpid(), started=time.time(), **meta), f)
        self.emit('note', f'{kind} session started: {title}')

    @classmethod
    def existing(cls, session_dir):
        """emit into a session that another process created (e.g. a long-running emulator host)"""
        s = cls.__new__(cls)
        s.dir = session_dir
        s.id = os.path.basename(session_dir)
        return s

    def set_child(self, pid):
        """Record the emulator's pid so the observatory knows the session is live while it runs."""
        path = os.path.join(self.dir, 'meta.json')
        with open(path) as f:
            m = json.load(f)
        m['child_pid'] = pid
        with open(path, 'w') as f:
            json.dump(m, f)

    def emit(self, kind, text, **data):
        ev = dict(t=round(time.time(), 3), kind=kind, text=text, **data)
        with open(os.path.join(self.dir, 'events.jsonl'), 'a') as f:
            f.write(json.dumps(ev) + '\n')
