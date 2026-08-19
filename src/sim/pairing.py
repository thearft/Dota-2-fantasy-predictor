"""Pairing rules for the Swiss group stage — deliberately pluggable.

Phase 0 confirmed *that* teams are paired within score groups (the round-by-round headers
on Liquipedia spell out 1-0/0-1, 2-0/1-1/0-2, and so on). It did not establish *which*
team in a score group faces which. That is unpublished, and it materially changes the
outcome distribution, so it stays a swappable function and Phase 7 reruns the whole
simulation under the alternative.

Every rule here honours two confirmed constraints:
  - pairs form only inside a score group;
  - a group with an odd number of teams leaves one team unpaired, and that team plays no
    match at all (it is not awarded a win). In round 5 that is the 4-0 and 0-4 teams.
"""
from __future__ import annotations

import random

MAX_PAIRING_ATTEMPTS = 40


def _bye_team(group: list[int], seeds: dict[int, int]) -> int:
    """Which team sits out an odd group. Only ever reachable with a group of size 1 in
    this format, but defined for generality: the weakest seed sits out."""
    return max(group, key=lambda t: seeds.get(t, 0))


def _try_random_pairing(group: list[int], history: set[frozenset], rng: random.Random):
    pool = list(group)
    rng.shuffle(pool)
    pairs, used = [], set()
    for i, a in enumerate(pool):
        if a in used:
            continue
        for b in pool[i + 1:]:
            if b in used or frozenset((a, b)) in history:
                continue
            pairs.append((a, b))
            used.update((a, b))
            break
        else:
            return None
    return pairs if len(used) == len(pool) else None


def score_group_no_rematch(group, history, rng, seeds):
    """Default: random draw inside the score group, avoiding rematches.

    Falls back to allowing a rematch only when no rematch-free perfect matching is found,
    which is the honest behaviour — refusing to pair would misreport the format.
    """
    for _ in range(MAX_PAIRING_ATTEMPTS):
        pairs = _try_random_pairing(group, history, rng)
        if pairs:
            return pairs
    pool = list(group)
    rng.shuffle(pool)
    return [(pool[i], pool[i + 1]) for i in range(0, len(pool) - 1, 2)]


def score_group_seeded(group, history, rng, seeds):
    """Alternative: strongest vs weakest inside the group (1v4, 2v3), rematches avoided.

    Used for the sensitivity analysis. A seeded rule compresses the outcome distribution
    relative to a random draw, because strong teams meet weak ones early.
    """
    ordered = sorted(group, key=lambda t: seeds.get(t, 0))
    n = len(ordered)
    pairs, used = [], set()
    for i in range(n // 2):
        a = ordered[i]
        if a in used:
            continue
        for j in range(n - 1, i, -1):
            b = ordered[j]
            if b in used or frozenset((a, b)) in history:
                continue
            pairs.append((a, b))
            used.update((a, b))
            break
        else:
            for j in range(n - 1, i, -1):
                b = ordered[j]
                if b not in used:
                    pairs.append((a, b))
                    used.update((a, b))
                    break
    return pairs


RULES = {
    "score_group_no_rematch": score_group_no_rematch,
    "score_group_seeded": score_group_seeded,
}


def get_rule(name: str):
    if name not in RULES:
        raise KeyError(f"unknown pairing_rule '{name}'; available: {sorted(RULES)}")
    return RULES[name]
