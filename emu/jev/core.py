"""Shared pieces of the Jev pipeline: actions, Jev's questions, the crop Jev looks at, outcome labels.

Pipeline (each step is its own script; data lives in emu/jev/data/):
  collect.py   play through the level; at each decision point save the frame and RAM state, and roll out every
               action from a snapshot to record what it leads to (labels come from RAM, not from Jev)
  perceive.py  ask Jev about every collected frame (one bundled request per frame)
  train.py     score Jev's answers against the RAM labels (held out by section) and learn the decision table
               (Jev's answers -> action) from the rollout outcomes; writes data/policy.json
  play.py      Jev plays live: one request per decision, the learned table chooses, no rewinds
"""
import io

from PIL import Image

FIELD_S = 1 / 59.94
HORIZON = 36            # fields an action is rolled out for when labelling
ACT_FIELDS = 14         # fields between decisions in play

# pad input per action: (field offset, buttons) held until the next entry or ACT_FIELDS
ACTIONS = {
    'run':       [(0, 'up')],
    'jump':      [(0, 'up+cross'), (6, 'up')],
    'long_jump': [(0, 'up+cross')],
    'spin':      [(0, 'up+square'), (4, 'up')],
    'wait':      [(0, 'none')],
    'back_off':  [(0, 'down')],
    'left':      [(0, 'up+left')],
    'right':     [(0, 'up+right')],
}

MODEL = 'jev-latest'
YES, NO = 0.7, 0.3
HAZARDS = ('pit_ahead', 'enemy_ahead', 'crate_ahead', 'blocked_ahead')

STATE_GAME = 'Crash Bandicoot, level 1 (N. Sanity Beach). The camera follows Crash from behind; the path leads away from the camera.'

QUESTIONS = {
    'crash_box': {'type': 'box', 'instructions': 'Where is Crash Bandicoot (the orange character in blue jeans) in `now.frame`?'},
    'crash_visible': {'type': 'noul', 'instructions': 'Is Crash Bandicoot, the orange character in blue jeans, visible in `now.frame`?',
                      'criteria': {'true': 'The orange character in blue jeans is on screen.',
                                   'false': 'No orange character in blue jeans is on screen.'}},
    'pit_ahead': {'type': 'noul', 'instructions': 'Is there a gap, pit or water in the ground shown in `now.ahead`?',
                  'criteria': {'true': 'The ground in the picture ends at a drop, a dark gap or water.',
                               'false': 'The ground in the picture is continuous sand, grass or wood.'}},
    'enemy_ahead': {'type': 'noul', 'instructions': 'Is there an animal or creature in `now.ahead`?',
                    'criteria': {'true': 'A crab, turtle, plant monster or other creature is in the picture.',
                                 'false': 'The picture shows only ground, plants, crates or scenery.'}},
    'crate_ahead': {'type': 'noul', 'instructions': 'Is there a wooden crate in `now.ahead`?',
                    'criteria': {'true': 'A wooden box with straps or a question mark is in the picture.',
                                 'false': 'No wooden box is in the picture.'}},
    'blocked_ahead': {'type': 'noul', 'instructions': 'Does a wall, log, rock or step block the path in `now.ahead`?',
                      'criteria': {'true': 'Something taller than a crate stands across the path in the picture.',
                                   'false': 'The path in the picture is open to walk along.'}},
}


def jev_state(on_ground):
    return {'game': STATE_GAME,
            'now': {'frame': 'slot-now', 'ahead': 'slot-ahead',
                    'ahead_note': 'the ground just in front of Crash, cut from now.frame',
                    'on_ground': on_ground}}


def crash_box(answers, prev):
    """Crash's box from this request when Jev says he's visible, else the previous one"""
    if (answers.get('crash_visible') or {}).get('noul', 0) >= YES and 'crash_box' in answers:
        return answers['crash_box'].get('box') or prev
    return prev


def ahead_crop(frame, box):
    """the ground in front of Crash: above his box (the path leads away from the camera), about 3.6 boxes wide.
    frame = (w, h, rgb); returns a frame whose short side is at least 300 px (Jev's image minimum is 280)"""
    w, h, rgb = frame
    img = Image.frombytes('RGB', (w, h), rgb)
    if box:
        bw, bh = (box['right'] - box['left']) * w, (box['bottom'] - box['top']) * h
        cx = (box['left'] + box['right']) / 2 * w
        x0, x1 = cx - 1.8 * bw, cx + 1.8 * bw
        y0, y1 = box['top'] * h - 2.2 * bh, box['bottom'] * h
    else:
        x0, x1, y0, y1 = w * 0.25, w * 0.75, h * 0.25, h * 0.85
    x0, x1, y0, y1 = max(0, int(x0)), min(w, int(x1)), max(0, int(y0)), min(h, int(y1))
    if x1 - x0 < 16 or y1 - y0 < 16:
        x0, x1, y0, y1 = int(w * 0.25), int(w * 0.75), int(h * 0.25), int(h * 0.85)
    # keep the crop between 1:2 and 2:1 (very thin images are rejected), widening the short side around its centre
    cw, ch = x1 - x0, y1 - y0
    if cw > 2 * ch:
        cy, ch = (y0 + y1) / 2, cw / 2
        y0, y1 = max(0, int(cy - ch / 2)), min(h, int(cy + ch / 2))
    elif ch > 2 * cw:
        cx2, cw = (x0 + x1) / 2, ch / 2
        x0, x1 = max(0, int(cx2 - cw / 2)), min(w, int(cx2 + cw / 2))
    crop = img.crop((x0, y0, x1, y1))
    if crop.width > 2 * crop.height or crop.height > 2 * crop.width:
        crop = img.crop((int(w * 0.25), int(h * 0.25), int(w * 0.75), int(h * 0.85)))
    s = max(1.0, 300 / min(crop.width, crop.height))
    crop = crop.resize((int(crop.width * s), int(crop.height * s)), Image.NEAREST)
    return (crop.width, crop.height, crop.tobytes())


def save_png(frame, path):
    w, h, rgb = frame
    Image.frombytes('RGB', (w, h), rgb).save(path, 'PNG')


def load_png(path):
    img = Image.open(path).convert('RGB')
    return (img.width, img.height, img.tobytes())


def noul(answers, key):
    return (answers.get(key) or {}).get('noul', 0.5)


def band(p):
    return 'yes' if p >= YES else 'no' if p <= NO else 'unsure'


def play_action(emu, act, fields=ACT_FIELDS, pace=None):
    """hold the action's pad input for `fields` fields. pace(): called every 2 fields (real-time pacing in play)"""
    seq = ACTIONS[act]
    for i, (off, b) in enumerate(seq):
        end = seq[i + 1][0] if i + 1 < len(seq) else fields
        emu.pad(b)
        n = end - off
        while n > 0:
            k = min(2, n) if pace else n
            emu.step(k)
            n -= k
            if pace:
                pace(k)


def outcome(s0, s1):
    """what an action did, from RAM states before and after (crash_memory.read_state)"""
    c0, c1 = s0['crash'], s1.get('crash', {})
    died = c1.get('life') == 'dying' or s1.get('deaths', 0) > s0['deaths'] or s1.get('mode') != 'gameplay'
    fell = died and c1.get('y', c0['y']) < c0['y'] - 250000
    progress = 0 if died else c0['z'] - c1.get('z', c0['z'])      # forward is -z on N. Sanity Beach
    return {'died': died, 'fell': fell, 'progress': progress,
            'crates': s1.get('crates_broken', s0['crates_broken']) - s0['crates_broken'],
            'wumpa': s1.get('wumpa', s0['wumpa']) - s0['wumpa']}


def value(o):
    """how good an outcome is, for choosing actions"""
    if o['died']:
        return -1000.0
    return o['progress'] / 100000.0 + 3.0 * o['crates'] + 0.5 * o['wumpa']


def labels(outs):
    """RAM ground truth for Jev's questions at this decision point, from the rollouts of every action"""
    run = outs['run']
    any_fell = any(o['fell'] for o in outs.values())
    jumps_ok = any(not outs[a]['died'] and outs[a]['progress'] > 60000 for a in ('jump', 'long_jump'))
    return {
        'pit_ahead': bool(run['fell'] or (any_fell and run['died'])),
        'enemy_ahead': bool(run['died'] and not run['fell']),
        'crate_ahead': bool(outs['spin']['crates'] > 0 or run['crates'] > 0),
        'blocked_ahead': bool(not run['died'] and run['progress'] < 20000 and jumps_ok),
    }
