"""The Swiss structure implies hard invariants. If any of these break, the format is
being simulated wrongly and every downstream probability is wrong with it.
"""
from __future__ import annotations

import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.common import load_config
from src.models.elo import series_win_prob
from src.sim import swiss
from src.sim.pairing import get_rule


def _fake(n=16, spread=0.0):
    teams = list(range(1, n + 1))
    ratings = {t: 1500 + spread * (n / 2 - t) for t in teams}
    return teams, ratings


def test_record_distribution_is_forced():
    """Within-score-group pairing forces 4-0:1, 4-1:2, 3-2:5, 2-3:5, 1-4:2, 0-4:1.

    This must hold in EVERY simulation, not on average — it is a structural consequence,
    and it is what makes the advancement cuts tiebreaker-free.
    """
    cfg = load_config()
    teams, ratings = _fake(spread=40)
    res = swiss.run(teams, ratings, cfg, n_sims=300)
    expected = {"4-0": 1, "4-1": 2, "3-2": 5, "2-3": 5, "1-4": 2, "0-4": 1}

    totals = Counter()
    for t in teams:
        for rec, p in res["per_team"][t]["records"].items():
            totals[rec] += p * 300
    for rec, count in expected.items():
        got = totals[rec] / 300
        assert abs(got - count) < 1e-6, f"record {rec}: expected {count} teams, got {got}"
    assert sum(totals.values()) / 300 == 16


def test_every_simulation_has_exact_bands():
    cfg = load_config()
    rules = swiss.check_format(cfg)
    teams, ratings = _fake(spread=0)
    idx = {t: i for i, t in enumerate(teams)}
    import numpy as np

    p = np.full((16, 16), 0.5)
    rng = random.Random(7)
    seeds = {t: i for i, t in enumerate(teams, 1)}
    fn = get_rule(rules["pairing_rule"])
    # Exact (wins, losses) bands after five rounds. The 4-0 and 0-4 teams play only four
    # matches because their round-5 score group has a single member.
    expected = Counter({(4, 0): 1, (4, 1): 2, (3, 2): 5, (2, 3): 5, (1, 4): 2, (0, 4): 1})
    for _ in range(200):
        wins, losses, _ = swiss.simulate_once(teams, p, idx, rules, rng, fn, seeds)
        assert Counter((wins[t], losses[t]) for t in teams) == expected
        assert sum(wins[t] + losses[t] for t in teams) == 2 * 39  # 39 matches over 5 rounds


def test_advance_counts_are_eight():
    """3 direct + 5 elimination-round winners = 8 playoff teams, every time."""
    cfg = load_config()
    teams, ratings = _fake(spread=60)
    res = swiss.run(teams, ratings, cfg, n_sims=500)
    total = sum(res["per_team"][t]["p_advance"] for t in teams)
    assert abs(total - 8.0) < 1e-9, total
    direct = sum(res["per_team"][t]["p_direct_to_playoffs"] for t in teams)
    assert abs(direct - 3.0) < 1e-9, direct


def test_stronger_team_advances_more_often():
    cfg = load_config()
    teams, ratings = _fake(spread=80)
    res = swiss.run(teams, ratings, cfg, n_sims=2000)
    best, worst = teams[0], teams[-1]
    assert res["per_team"][best]["p_advance"] > res["per_team"][worst]["p_advance"]


def test_series_win_prob_monotonic_and_bounded():
    assert abs(series_win_prob(0.5, 3) - 0.5) < 1e-12
    assert abs(series_win_prob(0.5, 5) - 0.5) < 1e-12
    assert series_win_prob(0.6, 3) > 0.6           # longer series favours the favourite
    assert series_win_prob(0.6, 5) > series_win_prob(0.6, 3)
    assert series_win_prob(0.4, 3) < 0.4
    for p in (0.0, 0.25, 0.5, 0.75, 1.0):
        assert 0.0 <= series_win_prob(p, 3) <= 1.0


def test_refuses_unconfirmed_format():
    cfg = load_config()
    bad = {**cfg, "swiss": {**cfg["swiss"], "n_rounds": 0}}
    try:
        swiss.check_format(bad)
    except Exception as exc:
        assert "n_rounds" in str(exc)
    else:
        raise AssertionError("simulation must refuse to run with n_rounds = 0")

    bad2 = {**cfg, "swiss": {**cfg["swiss"], "format_confirmed": False}}
    try:
        swiss.check_format(bad2)
    except Exception as exc:
        assert "format_confirmed" in str(exc)
    else:
        raise AssertionError("simulation must refuse to run when format is unconfirmed")
