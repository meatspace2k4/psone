#!/usr/bin/env python3
"""Evaluate Jev against RAM ground truth, then learn the decision table.

1. Perception: for each hazard question, accuracy of Jev's yes/no bands against the RAM labels from the
   rollouts, on a held-out section of the level (rows are split by progress along the level, not at random).
   Rows where Jev was unsure are counted separately, not as errors.
2. Policy: features = Jev's band for each hazard (yes / unsure / no) + on_ground. For every feature combination
   seen in training, the action with the best mean rollout value (core.value: death -1000, progress, crates,
   fruit) is chosen. Unseen combinations fall back to the best action over all rows that share the strongest
   single hazard band. Written to data/policy.json, readable as a table.
3. Policy check: on the held-out rows, how often the table's action dies in the rollout vs the best action.

usage: train.py [--data data/dataset] [--holdout 0.25]
"""
import argparse
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core  # noqa: E402


def key_of(answers, on_ground):
    return '|'.join(f'{h[:-6]}={core.band(core.noul(answers, h))}' for h in core.HAZARDS) + f'|ground={on_ground}'


def best_action(rows):
    tot = collections.defaultdict(float)
    for r in rows:
        for act, o in r['outcomes'].items():
            tot[act] += core.value(o)
    return max(tot, key=tot.get) if tot else 'run', {k: round(v / max(1, len(rows)), 2) for k, v in tot.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default=os.path.join(HERE, 'data', 'dataset'))
    ap.add_argument('--holdout', type=float, default=0.25)
    a = ap.parse_args()
    rows = {json.loads(l)['i']: json.loads(l) for l in open(os.path.join(a.data, 'rows.jsonl'))}
    for l in open(os.path.join(a.data, 'answers.jsonl')):
        j = json.loads(l)
        if j['i'] in rows:
            rows[j['i']]['answers'] = j['answers']
    rows = sorted((r for r in rows.values() if 'answers' in r), key=lambda r: r['progress'])
    cut = int(len(rows) * (1 - a.holdout))
    train, test = rows[:cut], rows[cut:]
    print(f'{len(rows)} rows with Jev answers: train {len(train)} (start of the level), held out {len(test)} (later section)')

    print('\nPerception (held-out section): Jev band vs RAM label')
    report = {}
    for h in core.HAZARDS:
        c = collections.Counter()
        for r in test:
            b, truth = core.band(core.noul(r['answers'], h)), r['labels'][h]
            c[(b, truth)] += 1
        decided = c[('yes', True)] + c[('yes', False)] + c[('no', True)] + c[('no', False)]
        correct = c[('yes', True)] + c[('no', False)]
        report[h] = {'accuracy_when_decided': round(correct / decided, 3) if decided else None,
                     'unsure': c[('unsure', True)] + c[('unsure', False)], 'positives': sum(v for (b, t), v in c.items() if t),
                     'yes_true': c[('yes', True)], 'yes_false': c[('yes', False)], 'no_true': c[('no', True)],
                     'no_false': c[('no', False)]}
        print(f'  {h:14s} {json.dumps(report[h])}')

    groups = collections.defaultdict(list)
    for r in train:
        groups[key_of(r['answers'], r['state']['crash']['on_ground'])].append(r)
    table = {}
    for k, g in sorted(groups.items()):
        act, means = best_action(g)
        table[k] = {'action': act, 'n': len(g), 'mean_value': means}
    fallback = {}
    for h in core.HAZARDS:
        g = [r for r in train if core.band(core.noul(r['answers'], h)) == 'yes']
        if g:
            fallback[h] = best_action(g)[0]
    default = best_action(train)[0]
    policy = {'table': table, 'fallback_by_hazard': fallback, 'default': default,
              'note': 'key = Jev band per hazard + on_ground; action = best mean rollout value in training rows'}
    json.dump(policy, open(os.path.join(HERE, 'data', 'policy.json'), 'w'), indent=1)
    print(f'\nPolicy: {len(table)} table entries, default {default}, fallback {fallback}')
    for k, v in sorted(table.items(), key=lambda kv: -kv[1]['n'])[:12]:
        print(f'  {k:70s} -> {v["action"]:9s} (n={v["n"]})')

    deaths = best_deaths = 0
    for r in test:
        act = choose(policy, r['answers'], r['state']['crash']['on_ground'])
        deaths += r['outcomes'][act]['died']
        best_deaths += r['outcomes'][max(r['outcomes'], key=lambda x: core.value(r['outcomes'][x]))]['died']
    print(f'\nHeld-out rollouts: policy action dies in {deaths}/{len(test)}; best possible dies in {best_deaths}/{len(test)}')
    json.dump({'perception': report, 'policy_deaths': deaths, 'best_deaths': best_deaths, 'held_out': len(test)},
              open(os.path.join(HERE, 'data', 'eval.json'), 'w'), indent=1)


def choose(policy, answers, on_ground):
    k = key_of(answers, on_ground)
    if k in policy['table']:
        return policy['table'][k]['action']
    for h in sorted(core.HAZARDS, key=lambda h: -core.noul(answers, h)):
        if core.band(core.noul(answers, h)) == 'yes' and h in policy['fallback_by_hazard']:
            return policy['fallback_by_hazard'][h]
    return policy['default']


if __name__ == '__main__':
    main()
