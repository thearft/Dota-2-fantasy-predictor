"""Rating-model and series-reconstruction invariants."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.models.elo import EloModel, EloParams, expected_score, series_win_prob
from src.transform.series import SERIES_TYPE_TO_BO, tier_key


def _params(**kw):
    base = dict(initial_rating=1500, k_factor=32, decay_start_days=45,
                decay_rate_per_week=0.02, roster_shock_alpha=0.6,
                tier_weight={"tier1": 1.0, "unknown": 0.6},
                lan_weight={"lan": 1.15, "online": 1.0, "unknown": 1.0})
    return EloParams(**{**base, **kw})


def _frame(rows):
    df = pd.DataFrame(rows)
    df["ts"] = df["start_time"]
    df["a_won"] = df["winner_id"] == df["team_a_id"]
    p = _params()
    df["w_context"] = [p.context_weight(t, l) for t, l in zip(df["tier"], df["is_lan"])]
    return df


def test_elo_is_zero_sum_without_decay_or_shock():
    p = _params(decay_rate_per_week=0.0, roster_shock_alpha=0.0)
    rows = [{"start_time": 1000 * i, "team_a_id": 1, "team_b_id": 2, "winner_id": 1,
             "tier": "tier1", "is_lan": True} for i in range(1, 30)]
    m = EloModel(p)
    m.run(_frame(rows))
    assert abs(sum(m.ratings.values()) - 2 * 1500) < 1e-6


def test_winner_gains_loser_loses():
    p = _params(decay_rate_per_week=0.0, roster_shock_alpha=0.0)
    m = EloModel(p)
    m.run(_frame([{"start_time": 0, "team_a_id": 1, "team_b_id": 2, "winner_id": 1,
                   "tier": "tier1", "is_lan": True}]))
    assert m.ratings[1] > 1500 > m.ratings[2]


def test_context_weight_scales_the_update():
    deltas = {}
    for t, lan in (("tier1", True), ("unknown", False)):
        p = _params(decay_rate_per_week=0.0, roster_shock_alpha=0.0)
        m = EloModel(p)
        m.run(_frame([{"start_time": 0, "team_a_id": 1, "team_b_id": 2, "winner_id": 1,
                       "tier": t, "is_lan": lan}]))
        deltas[(t, lan)] = m.ratings[1] - 1500
    # tier1 LAN (1.0 * 1.15) must move ratings more than unknown online (0.6 * 1.0)
    assert deltas[("tier1", True)] > deltas[("unknown", False)]


def test_inactivity_decay_pulls_toward_the_pool_mean():
    p = _params(decay_rate_per_week=0.10, roster_shock_alpha=0.0)
    m = EloModel(p)
    m.ratings[7] = 1900.0
    m.last_played[7] = 0.0
    snap = {"ratings": {7: 1900.0}, "last_played": {7: 0.0}}
    fresh = m.rating_at(7, 40 * 86400, snap)      # inside decay_start_days
    stale = m.rating_at(7, 400 * 86400, snap)     # long idle
    assert fresh == 1900.0
    assert 1500.0 < stale < 1900.0


def test_roster_shock_regresses_toward_the_mean():
    p = _params(decay_rate_per_week=0.0, roster_shock_alpha=0.6)
    m = EloModel(p)
    m.ratings[3] = 1900.0
    m.last_played[3] = 0.0
    # all five players replaced at t=100 -> w = 1.0
    r = m._settle(3, 200.0, {3: [(100.0, 1.0)]})
    assert abs(r - (1900 - 0.6 * 1.0 * (1900 - 1500))) < 1e-9
    assert r < 1900.0


def test_expected_score_symmetry_and_scale():
    assert abs(expected_score(1500, 1500) - 0.5) < 1e-12
    assert abs(expected_score(1900, 1500) + expected_score(1500, 1900) - 1.0) < 1e-12
    # a larger divisor must pull the probability toward 0.5
    assert expected_score(1700, 1500, 800) < expected_score(1700, 1500, 400)


def test_series_win_prob_matches_hand_computation():
    p = 0.6
    assert abs(series_win_prob(p, 3) - (p**2 + 2 * p**2 * (1 - p))) < 1e-12
    assert abs(series_win_prob(p, 5)
               - (p**3 + 3 * p**3 * (1 - p) + 6 * p**3 * (1 - p) ** 2)) < 1e-12


def test_series_type_decoding_is_the_observed_one():
    assert SERIES_TYPE_TO_BO == {0: 1, 1: 3, 2: 5, 3: 2}


def test_tier_key_splits_qualifiers_and_showmatches():
    assert tier_key("1", None) == "tier1"
    assert tier_key("1", "Qualifier") == "tier1_qualifier"
    assert tier_key("2", "qualifier") == "tier2_qualifier"
    assert tier_key("3", "showmatch") == "showmatch"
    assert tier_key("4", "Show Match") == "showmatch"
    assert tier_key("", None) == "unknown"
    assert tier_key(None, None) == "unknown"
