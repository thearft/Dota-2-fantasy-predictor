"""Phase 5 — Monte Carlo of the TI 2026 Swiss group stage.

Format is taken from `[swiss]` in config.toml, which Phase 0 filled in from Liquipedia.
The module refuses to run while `format_confirmed` is false or `n_rounds` is 0 — that
guard is the point of the spec's `n_rounds = 0` default, so it is enforced rather than
assumed.

Structure being simulated (docs/PHASE0.md has the evidence):
  - 5 rounds, every match Bo3, pairing strictly inside score groups;
  - a score group of odd size leaves one team unpaired, and that team plays no match
    (round 5: the 4-0 and 0-4 teams);
  - final records are therefore forced to 4-0:1, 4-1:2, 3-2:5, 2-3:5, 1-4:2, 0-4:1;
  - places 1-3 go straight to playoffs, 4-13 to a single Bo3 elimination round where
    the 3-2 teams meet the 2-3 teams and five winners advance, 14-16 are out.

Because the cuts land exactly on record boundaries, no tiebreaker is needed to decide who
advances. Tiebreakers would only order teams *inside* a record band, and those rules are
unpublished — so placement inside a band is reported as genuinely undetermined rather
than invented.
"""
from __future__ import annotations

import random
from collections import defaultdict

import numpy as np

from ..common import require
from ..models.elo import series_win_prob
from .pairing import get_rule


def check_format(cfg) -> dict:
    s = cfg["swiss"]
    require(
        s.get("format_confirmed") is True,
        "config [swiss].format_confirmed is not true — the group-stage format has not been "
        "verified against Liquipedia. Refusing to simulate.",
    )
    require(
        int(s.get("n_rounds", 0)) > 0,
        "config [swiss].n_rounds is 0 — the pipeline refuses to run the simulation until a "
        "human has filled in the confirmed format (TI2026_MODEL.md §10).",
    )
    require(int(s["n_teams"]) % 2 == 0, "n_teams must be even for Swiss pairing")
    return s


def simulate_once(teams, p_matrix, idx, rules, rng, pair_fn, seeds):
    """One tournament. Returns {team: (wins, losses)} and the advancement outcome."""
    n_rounds = rules["n_rounds"]
    bo = rules["bo_format"]
    wins = dict.fromkeys(teams, 0)
    losses = dict.fromkeys(teams, 0)
    history: set[frozenset] = set()

    for _ in range(n_rounds):
        groups: dict[tuple[int, int], list[int]] = defaultdict(list)
        for t in teams:
            groups[(wins[t], losses[t])].append(t)

        for key in sorted(groups, key=lambda k: (-k[0], k[1])):
            group = groups[key]
            if len(group) < 2:
                continue  # unpaired: plays no match this round, record unchanged
            playing = list(group)
            if len(playing) % 2:
                sit = _weakest(playing, seeds)
                playing.remove(sit)
            for a, b in pair_fn(playing, history, rng, seeds):
                history.add(frozenset((a, b)))
                p = p_matrix[idx[a], idx[b]]
                if rng.random() < series_win_prob(p, bo):
                    wins[a] += 1
                    losses[b] += 1
                else:
                    wins[b] += 1
                    losses[a] += 1

    return wins, losses, history


def _weakest(group, seeds):
    return max(group, key=lambda t: seeds.get(t, 0))


def resolve_outcome(teams, wins, losses, rules, rng, p_matrix, idx, seeds):
    """Map final records to advancement, then play the elimination round."""
    by_record: dict[tuple[int, int], list[int]] = defaultdict(list)
    for t in teams:
        by_record[(wins[t], losses[t])].append(t)

    # Bands ordered by wins desc then losses asc, so 4-0 outranks 4-1 (it played one fewer
    # match because its round-5 score group had a single member). Inside a band the order
    # is genuinely undetermined — TI publishes no tiebreaker — so it is drawn at random
    # rather than invented.
    ordered: list[int] = []
    for key in sorted(by_record, key=lambda k: (-k[0], k[1])):
        band = by_record[key][:]
        rng.shuffle(band)
        ordered.extend(band)

    direct = rules["direct_advance_slots"]
    elim_n = rules["elim_round_slots"]
    advanced = set(ordered[:direct])
    elim_pool = ordered[direct: direct + elim_n]
    eliminated = set(ordered[direct + elim_n:])

    # Elimination round: five Bo3s, the 3-2 half against the 2-3 half, bracket-seeded
    # (best surviving vs worst). Five winners reach the playoffs.
    half = len(elim_pool) // 2
    upper, lower = elim_pool[:half], elim_pool[half:][::-1]
    elim_winners = []
    for a, b in zip(upper, lower):
        p = p_matrix[idx[a], idx[b]]
        if rng.random() < series_win_prob(p, rules["elim_round_bo"]):
            elim_winners.append(a)
            eliminated.add(b)
        else:
            elim_winners.append(b)
            eliminated.add(a)

    return ordered, advanced | set(elim_winners), eliminated


def run(teams, ratings, cfg, pairing_rule=None, pred_scale=400.0, n_sims=None, seed=None,
        p_matrix=None):
    """Monte Carlo the group stage. Returns per-team aggregates plus the raw draws.

    `pred_scale` is the holdout-calibrated divisor from validation. Using the raw 400 here
    would make the simulation systematically overconfident in exactly the way the
    validation showed the ratings to be.
    """
    from ..models.elo import expected_score

    rules = check_format(cfg)
    rule_name = pairing_rule or rules["pairing_rule"]
    pair_fn = get_rule(rule_name)
    n_sims = n_sims or cfg["simulation"]["n_simulations"]
    rng = random.Random(seed if seed is not None else cfg["simulation"]["random_seed"])

    teams = list(teams)
    idx = {t: i for i, t in enumerate(teams)}
    n = len(teams)
    require(n == rules["n_teams"], f"{n} teams supplied, config says {rules['n_teams']}")

    # Per-game win probability matrix, computed once.
    if p_matrix is None:
        p_matrix = np.zeros((n, n))
        for a in teams:
            for b in teams:
                if a != b:
                    p_matrix[idx[a], idx[b]] = expected_score(
                        ratings[a], ratings[b], scale=pred_scale)
    else:
        p_matrix = np.asarray(p_matrix)
        require(p_matrix.shape == (n, n),
                f"p_matrix shape {p_matrix.shape} does not match {n} teams")

    # Seeds by rating rank (the real seeding is unpublished); only used for tiebreaks
    # inside a pairing rule and to choose which team sits out an odd group.
    seeds = {t: r for r, t in enumerate(sorted(teams, key=lambda x: -ratings[x]), 1)}

    records = defaultdict(lambda: defaultdict(int))
    advance = dict.fromkeys(teams, 0)
    direct = dict.fromkeys(teams, 0)
    placements = {t: [] for t in teams}

    for _ in range(n_sims):
        wins, losses, _ = simulate_once(teams, p_matrix, idx, rules, rng, pair_fn, seeds)
        ordered, advanced, _elim = resolve_outcome(
            teams, wins, losses, rules, rng, p_matrix, idx, seeds)
        for pos, t in enumerate(ordered, 1):
            placements[t].append(pos)
        for t in teams:
            records[t][(wins[t], losses[t])] += 1
            if t in advanced:
                advance[t] += 1
        for t in ordered[: rules["direct_advance_slots"]]:
            direct[t] += 1

    out = {}
    for t in teams:
        pl = np.array(placements[t])
        out[t] = {
            "p_advance": advance[t] / n_sims,
            "p_direct_to_playoffs": direct[t] / n_sims,
            "records": {f"{w}-{l}": c / n_sims for (w, l), c in sorted(records[t].items(),
                                                                      key=lambda kv: -kv[0][0])},
            "placement_mean": float(pl.mean()),
            "placement_p05": float(np.percentile(pl, 5)),
            "placement_p95": float(np.percentile(pl, 95)),
            "placement_median": float(np.median(pl)),
        }
    return {"per_team": out, "n_sims": n_sims, "pairing_rule": rule_name,
            "placements": {t: placements[t] for t in teams}}
