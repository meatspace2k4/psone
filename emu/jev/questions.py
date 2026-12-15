"""Every word sent to Jev, and the thresholds code reads the answers with. Edit wording here only.

One request per hard decision point. The state holds the picture now (before the decision) and, for
each candidate move still in contention, the picture after it plus the RAM numbers that describe it.
Questions about the picture now feed the hazard rows of the truth table in play.py; one question per
candidate feeds that candidate's score. Code makes the decision (play.decide).
"""
MODEL = 'jev-latest'  # Box and images need Jev 1.14; jev-latest is 1.14.0
YES, NO = 0.7, 0.3    # Noul above YES reads as yes, below NO as no; between is unsettled

# Questions about `now.frame`, the picture at the decision point (Crash seen from behind, the path
# leads away from the camera).
NOW = {
    'pit_ahead': {
        'type': 'noul',
        'instructions': 'Is there a gap or pit in the ground on the path in front of Crash in `now.frame`?',
        'criteria': {
            'true': 'The ground Crash is running on ends ahead of him at a drop, water, or a gap he would fall into.',
            'false': 'The ground continues in front of Crash with no drop.',
        },
    },
    'enemy_ahead': {
        'type': 'noul',
        'instructions': 'Is there an enemy creature on the path in front of Crash in `now.frame`?',
        'criteria': {
            'true': 'A creature such as a crab, turtle, or plant is on or beside the path ahead of Crash.',
            'false': 'The path ahead of Crash has no creatures on it.',
        },
    },
    'crate_ahead': {
        'type': 'noul',
        'instructions': 'Is there a crate on the path directly in front of Crash in `now.frame`?',
        'criteria': {
            'true': 'A wooden or metal box sits on the ground in Crash\'s way, within a few steps of him.',
            'false': 'No box sits in Crash\'s way; boxes off to the side of the path do not count.',
        },
    },
    'blocked_ahead': {
        'type': 'noul',
        'instructions': 'Is Crash\'s way forward blocked by something taller than his knees in `now.frame`?',
        'criteria': {
            'true': 'A wall, step, log, or stack of boxes stands across the path right in front of Crash.',
            'false': 'Crash could keep running forward without climbing over anything.',
        },
    },
    'path_turn': {
        'type': 'choice',
        'instructions': 'Which way does the path continue from where Crash stands in `now.frame`?',
        'criteria': {
            'straight': 'The path continues straight ahead, away from the camera.',
            'left': 'The path bends toward the left side of the picture.',
            'right': 'The path bends toward the right side of the picture.',
        },
    },
}


def candidate_question(name):
    """Per-candidate question about the picture after that move (state path candidates.<name>.frame)."""
    return {
        'type': 'noul',
        'instructions': f'Is Crash standing close to the edge of a drop in `candidates.{name}.frame`?',
        'criteria': {
            'true': 'Crash stands within a step of where the ground ends at a pit, water, or cliff.',
            'false': 'Crash stands on ground that continues around him, away from any drop.',
        },
    }


def candidate_key(name):
    return f'edge_{name}'


# What the RAM numbers in the state mean, sent with them so the model reads names, not raw ids.
STATE_NOTES = {
    'game': 'Crash Bandicoot, level 1 (N. Sanity Beach). The camera follows Crash from behind.',
    'candidates': 'Each candidate is a move Crash could make now; its frame is the picture after the move.',
}
