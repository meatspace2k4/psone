"""TypeSafe System One client for the player: one bundled request per hard decision point.

Live mode posts to https://api.typesafe.ai/v1/systemone with the key from ~/.config/typesafe (a raw key
line or KEY=value; TYPESAFE_API_KEY in the environment wins). The key goes only into the Authorization
header: it is never printed or logged. Dry-run mode sends nothing; it answers from the caller's RAM
heuristics.

Every request (live or dry) is appended to <log>: the exact JSON body, except that each image's
data_base64 is replaced by its byte count and sha1 (the PNG itself is saved beside the log as
<sha1>.png while the saved-image budget lasts), so the log stays small enough for the scratch disk.
"""
import base64
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request
import uuid

from PIL import Image

import questions as Q

URL = 'https://api.typesafe.ai/v1/systemone'
PRICE_PER_TOKEN = 0.042 / 1e6  # USD per input token, Jev 1.14 (docs.typesafe.ai/go/models); output is free


def load_key():
    k = os.environ.get('TYPESAFE_API_KEY')
    if k:
        return k.strip()
    path = os.path.expanduser('~/.config/typesafe')
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' in line:
                line = line.split('=', 1)[1].strip().strip('"\'')
            return line
    raise RuntimeError(f'no API key in {path}')


def png_bytes(frame):
    """(w, h, rgb) -> PNG bytes, scaled 2x so a 512x240 game picture meets the 280-pixel minimum side."""
    w, h, rgb = frame
    img = Image.frombytes('RGB', (w, h), rgb)
    scale = 2 if min(w, h) < 280 else 1
    if scale > 1:
        img = img.resize((w * scale, h * scale), Image.NEAREST)
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    return buf.getvalue()


class SpendCap(Exception):
    pass


class Jev:
    def __init__(self, live, log_path, cap_usd=None, save_image_mb=150):
        self.live = live
        self.log_path = log_path
        self.cap_usd = cap_usd
        self.requests = 0
        self.input_tokens = 0
        self.est_usd = 0.0
        self.image_budget = save_image_mb * 1e6
        self._key = load_key() if live else None

    def request(self, state, questions, frames, heuristic=None):
        """state: JSON with image slots named by keys of `frames` ({slot: (w,h,rgb)}); each slot string in
        state is swapped for a fresh asset reference. heuristic(): the dry-run answers.
        Returns (answers, record) where answers has the API's answer shape."""
        assets, refs, log_assets = {}, {}, {}
        for slot, fr in frames.items():
            data = png_bytes(fr)
            ref = f'img-{uuid.uuid4()}'
            refs[slot] = ref
            assets[ref] = {'type': 'image', 'format': 'png', 'data_base64': base64.b64encode(data).decode('ascii')}
            sha = hashlib.sha1(data).hexdigest()[:16]
            log_assets[ref] = {'type': 'image', 'format': 'png',
                               'data_base64': f'<{len(data)} bytes PNG {fr[0]*2 if min(fr[:2]) < 280 else fr[0]}x'
                                              f'{fr[1]*2 if min(fr[:2]) < 280 else fr[1]}, sha1 {sha}, saved {sha}.png>'}
            if self.image_budget > len(data):
                self.image_budget -= len(data)
                with open(os.path.join(os.path.dirname(self.log_path), f'{sha}.png'), 'wb') as f:
                    f.write(data)
        state = _swap(state, refs)
        body = {'model': Q.MODEL, 'state': state, 'questions': questions, 'assets': assets}
        logged = dict(body, assets=log_assets)
        est_tokens = len(json.dumps(dict(body, assets={}))) // 4 + 1600 * len(frames)
        if self.cap_usd is not None and self.est_usd + est_tokens * PRICE_PER_TOKEN > self.cap_usd:
            raise SpendCap(f'next request would pass the ${self.cap_usd} cap (spent ~${self.est_usd:.4f})')
        rec = {'t': time.time(), 'mode': 'live' if self.live else 'dry-run', 'url': URL,
               'headers': {'Authorization': 'Bearer <TYPESAFE_API_KEY>', 'TypeSafe-Danger-Zone-Images': 'true',
                           'Content-Type': 'application/json'},
               'body': logged}
        t0 = time.time()
        if self.live:
            resp = self._post(body)
            answers = resp['answers']
            tokens = resp.get('usage', {}).get('input_tokens', est_tokens)
            rec['model'] = resp.get('model')
        else:
            answers = heuristic()
            tokens = est_tokens
        self.requests += 1
        self.input_tokens += tokens
        self.est_usd += tokens * PRICE_PER_TOKEN
        rec.update(seconds=round(time.time() - t0, 3), input_tokens=tokens, answers=answers,
                   requests_so_far=self.requests, usd_so_far=round(self.est_usd, 6))
        with open(self.log_path, 'a') as f:
            f.write(json.dumps(rec) + '\n')
        return answers, rec

    def _post(self, body):
        data = json.dumps(body).encode()
        for attempt in range(4):
            req = urllib.request.Request(URL, data=data, method='POST', headers={
                'Authorization': f'Bearer {self._key}', 'TypeSafe-Danger-Zone-Images': 'true',
                'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors='replace')[:500]
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(float(e.headers.get('retry-after') or 2 ** attempt))
                    continue
                raise RuntimeError(f'TypeSafe HTTP {e.code}: {detail}') from None
            except urllib.error.URLError as e:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f'TypeSafe unreachable: {e.reason}') from None


def _swap(x, refs):
    if isinstance(x, dict):
        return {k: _swap(v, refs) for k, v in x.items()}
    if isinstance(x, list):
        return [_swap(v, refs) for v in x]
    if isinstance(x, str) and x in refs:
        return refs[x]
    return x
