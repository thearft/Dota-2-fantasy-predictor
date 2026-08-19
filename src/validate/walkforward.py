"""Phase 6 — the validation gate. Nothing is predicted until this runs.

Protocol: train on everything up to T, predict series in (T, T+30d], step T monthly.
Ratings are frozen inside each window — no peeking at results as the window plays out.
That mirrors the actual task: predict a tournament from a pre-tournament snapshot.

**Tuning and validation use disjoint folds.** The spec asks for hyperparameters fitted on
a walk-forward holdout and for the model to be validated on a walk-forward holdout; doing
both on the same folds reports the tuner's best draw as if it were an honest estimate. So
the 12 months are split: the older half tunes, the newer half validates and is never seen
by the grid search.

Run: python -m src.validate.walkforward
"""
from __future__ import annotations

import itertools
import json
import math
from datetime import datetime, timedelta, timezone

import duckdb
import numpy as np
import pandas as pd

from ..common import DB_PATH, OUTPUT, console, load_config, require
from ..models.elo import (EloModel, EloParams, expected_score, load_roster_changes,
                          prepare_games, series_win_prob)
from ..models.glicko import Glicko2Model, GlickoParams

EPS = 1e-15


# ---------------------------------------------------------------- metrics


def log_loss(p: np.ndarray, y: np.ndarray) -> float:
    p = np.clip(p, EPS, 1 - EPS)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def brier(p: np.ndarray, y: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


def brier_decomposition(p: np.ndarray, y: np.ndarray, bins: int = 10) -> dict:
    """Murphy decomposition: Brier = reliability - resolution + uncertainty."""
    base = float(np.mean(y))
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    rel = res = 0.0
    n = len(p)
    for b in range(bins):
        m = idx == b
        nk = int(m.sum())
        if not nk:
            continue
        pk, ok = float(np.mean(p[m])), float(np.mean(y[m]))
        rel += nk * (pk - ok) ** 2
        res += nk * (ok - base) ** 2
    return {
        "reliability": rel / n,
        "resolution": res / n,
        "uncertainty": base * (1 - base),
        "base_rate": base,
    }


def reliability_table(p: np.ndarray, y: np.ndarray, bins: int = 10) -> list[dict]:
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    out = []
    for b in range(bins):
        m = idx == b
        out.append({
            "bin": f"{edges[b]:.1f}-{edges[b+1]:.1f}",
            "n": int(m.sum()),
            "predicted": float(np.mean(p[m])) if m.any() else None,
            "observed": float(np.mean(y[m])) if m.any() else None,
        })
    return out


# ---------------------------------------------------------------- data


def load_frames(cfg) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    games = con.execute("""
        SELECT match_id, start_time, team_a_id, team_b_id, winner_id, tier, is_lan
        FROM games ORDER BY start_time
    """).df()
    series = con.execute("""
        SELECT series_id, start_time, team_a_id, team_b_id, score_a, score_b,
               bo_format, tier, is_lan
        FROM series
        WHERE data_quality NOT LIKE '%incomplete%'
          AND data_quality NOT LIKE '%ambiguous%'
          AND data_quality NOT LIKE '%drawn%'
          AND bo_format IN (3, 5)
        ORDER BY start_time
    """).df()
    rc = load_roster_changes(con, cfg["elo"]["initial_rating"])
    con.close()
    series["ts"] = series["start_time"].astype("datetime64[s]").astype("int64")
    series["a_won"] = series["score_a"] > series["score_b"]
    require(len(series) > 0, "no decided series available for evaluation")
    return games, series, rc


def make_folds(cfg) -> list[float]:
    as_of = datetime.fromisoformat(cfg["data"]["as_of_date"]).replace(tzinfo=timezone.utc)
    months = cfg["validation"]["holdout_months"]
    step = cfg["validation"]["walk_forward_step_days"]
    start = as_of - timedelta(days=months * 30.4375)
    out, t = [], start
    while t < as_of:
        out.append(t.timestamp())
        t += timedelta(days=step)
    return out


# ---------------------------------------------------------------- evaluation


def collect_predictions(games_df, series_df, rc, params: EloParams, folds, step_days) -> dict:
    """One Elo pass; return the rating gap and outcome for every series in a fold window."""
    prepared = prepare_games(games_df, params)
    model = EloModel(params)
    res = model.run(prepared, roster_changes=rc, snapshot_times=folds)

    gaps, bos, ys, tiers = [], [], [], []
    for t in folds:
        snap = res["snapshots"].get(t)
        if snap is None:
            continue
        win = series_df[(series_df["ts"] > t) & (series_df["ts"] <= t + step_days * 86400)]
        for row in win.itertuples():
            ra = model.rating_at(int(row.team_a_id), row.ts, snap)
            rb = model.rating_at(int(row.team_b_id), row.ts, snap)
            gaps.append(ra - rb)
            bos.append(int(row.bo_format))
            ys.append(1.0 if row.a_won else 0.0)
            tiers.append(row.tier)
    return {"gap": np.array(gaps), "bo": np.array(bos), "y": np.array(ys), "tier": tiers}


def probs_from_gaps(gap: np.ndarray, bo: np.ndarray, scale: float) -> np.ndarray:
    """Per-game probability from the rating gap, lifted to the series format.

    Closed forms rather than the scalar helper: the scale fit calls this ~30 times per
    grid combination, and a Python loop over every series would dominate the search.
        Bo3: 3p^2 - 2p^3          Bo5: 10p^3 - 15p^4 + 6p^5
    """
    p = 1.0 / (1.0 + 10.0 ** (-gap / scale))
    out = np.where(
        bo == 3,
        3 * p**2 - 2 * p**3,
        10 * p**3 - 15 * p**4 + 6 * p**5,
    )
    return out


def fit_scale(coll: dict, bounds=(150.0, 3000.0)) -> float:
    """1-D calibration of the prediction scale by log-loss. Cheap: ratings already exist."""
    from scipy.optimize import minimize_scalar

    if len(coll["y"]) == 0:
        return 400.0

    def obj(s: float) -> float:
        return log_loss(probs_from_gaps(coll["gap"], coll["bo"], float(s)), coll["y"])

    r = minimize_scalar(obj, bounds=bounds, method="bounded", options={"xatol": 1.0})
    return float(r.x)


def score(coll: dict, scale: float) -> dict:
    if len(coll["y"]) == 0:
        return {"n": 0, "log_loss": float("inf")}
    p, y = probs_from_gaps(coll["gap"], coll["bo"], scale), coll["y"]
    return {"n": int(len(p)), "log_loss": log_loss(p, y), "brier": brier(p, y),
            "accuracy": float(np.mean((p > 0.5) == (y > 0.5))), "p": p, "y": y}


def evaluate_params(games_df, series_df, rc, cfg, params: EloParams, folds: list[float],
                    step_days: int, scale: float | None = None) -> dict:
    coll = collect_predictions(games_df, series_df, rc, params, folds, step_days)
    s = scale if scale is not None else params.pred_scale
    out = score(coll, s)
    out["scale"] = s
    out["collected"] = coll
    return out


def tune(games_df, series_df, rc, cfg, tune_folds, step_days) -> tuple[EloParams, list[dict]]:
    g = cfg["tuning"]
    grid = list(itertools.product(
        g["k_factor_grid"], g["decay_rate_per_week_grid"],
        g["roster_shock_alpha_grid"], g["tier_weight_unknown_grid"]))
    console.log(f"grid search: {len(grid)} combinations on {len(tune_folds)} tuning folds")

    trials, best, best_ll = [], None, float("inf")
    for i, (k, decay, alpha, unk) in enumerate(grid, 1):
        p = EloParams.from_config(cfg, k_factor=float(k), decay_rate_per_week=float(decay),
                                  roster_shock_alpha=float(alpha))
        p.tier_weight = {**p.tier_weight, "unknown": float(unk)}
        coll = collect_predictions(games_df, series_df, rc, p, tune_folds, step_days)
        s = fit_scale(coll)          # calibration fitted on tuning folds only
        p.pred_scale = s
        m = score(coll, s)
        trials.append({"k_factor": k, "decay_rate_per_week": decay,
                       "roster_shock_alpha": alpha, "tier_weight_unknown": unk,
                       "pred_scale": round(s, 1), "log_loss": m["log_loss"], "n": m["n"]})
        if m["log_loss"] < best_ll:
            best_ll, best = m["log_loss"], p
        if i % 50 == 0:
            console.log(f"  {i}/{len(grid)} best log-loss {best_ll:.4f}")
    require(
        best is not None,
        "every grid combination scored zero series — the tuning folds contain no evaluable "
        "series. Check the fold timestamps against the series timestamps (unit mismatch).",
    )
    return best, trials


def evaluate_glicko(games_df, series_df, cfg, elo_params, tune_folds, val_folds, step):
    """Glicko-2 on the same protocol, with a temperature fitted on the tuning folds.

    Glicko-2's expectation already widens with RD, but it is overconfident for the same
    reason Elo is, so it gets the same treatment — calibrated on tuning folds, applied
    unchanged to validation.
    """
    from scipy.optimize import minimize_scalar

    gm = Glicko2Model(GlickoParams.from_config(cfg))
    prep = prepare_games(games_df, elo_params)
    res = gm.run(prep, snapshot_times=sorted(set(tune_folds) | set(val_folds)))

    def collect(folds):
        ps, ys, bos, tiers = [], [], [], []
        for t in folds:
            snap = res["snapshots"].get(t)
            if not snap:
                continue
            win = series_df[(series_df["ts"] > t) & (series_df["ts"] <= t + step * 86400)]
            gm.rating, gm.rd = snap["rating"], snap["rd"]
            for row in win.itertuples():
                ps.append(gm.expected(int(row.team_a_id), int(row.team_b_id)))
                bos.append(int(row.bo_format))
                ys.append(1.0 if row.a_won else 0.0)
                tiers.append(row.tier)
        return np.array(ps), np.array(bos), np.array(ys), tiers

    def temper(pg, bo, temp):
        odds = np.clip(pg, EPS, 1 - EPS)
        logit = np.log(odds / (1 - odds)) / temp
        pg2 = 1.0 / (1.0 + np.exp(-logit))
        return np.array([series_win_prob(float(x), int(n)) for x, n in zip(pg2, bo)])

    tp, tb, ty, _ = collect(tune_folds)
    temp = 1.0
    if len(ty):
        r = minimize_scalar(lambda s: log_loss(temper(tp, tb, float(s)), ty),
                            bounds=(0.5, 8.0), method="bounded", options={"xatol": 0.01})
        temp = float(r.x)

    vp, vb, vy, vtier = collect(val_folds)
    gm.rating, gm.rd = res["final"]["rating"], res["final"]["rd"]
    return (temper(vp, vb, temp) if len(vy) else np.array([])), vy, temp, vtier


def baselines(games_df, series_df, rc, cfg, params, folds, step_days) -> dict:
    """Coin flip, and higher-rating-wins (accuracy only)."""
    m = evaluate_params(games_df, series_df, rc, cfg, params, folds, step_days)
    p, y = m["p"], m["y"]
    coin = np.full_like(p, 0.5)
    return {
        "model": {"log_loss": log_loss(p, y), "brier": brier(p, y),
                  "accuracy": float(np.mean((p > 0.5) == (y > 0.5))), "n": int(len(p))},
        "coin_flip": {"log_loss": log_loss(coin, y), "brier": brier(coin, y),
                      "accuracy": 0.5},
        "higher_rating": {"accuracy": float(np.mean((p > 0.5) == (y > 0.5)))},
        "market_odds": None,
    }


def main() -> None:
    cfg = load_config()
    console.rule("[bold]Phase 6 — walk-forward validation gate")
    step = cfg["validation"]["walk_forward_step_days"]

    games_df, series_df, rc = load_frames(cfg)
    console.log(f"{len(games_df):,} games | {len(series_df):,} decided multi-game series")

    folds = make_folds(cfg)
    half = len(folds) // 2
    tune_folds, val_folds = folds[:half], folds[half:]
    console.log(f"{len(folds)} folds -> {len(tune_folds)} for tuning, "
                f"{len(val_folds)} held back for validation")

    best, trials = tune(games_df, series_df, rc, cfg, tune_folds, step)
    console.log(f"[green]best params[/] K={best.k_factor} decay={best.decay_rate_per_week} "
                f"alpha={best.roster_shock_alpha} w_unknown={best.tier_weight['unknown']} "
                f"pred_scale={best.pred_scale:.0f}")

    # Validation uses the scale fitted on the TUNING folds. Refitting it here would be
    # fitting a parameter on the test set.
    default = EloParams.from_config(cfg)
    val_best = evaluate_params(games_df, series_df, rc, cfg, best, val_folds, step,
                               scale=best.pred_scale)
    val_default = evaluate_params(games_df, series_df, rc, cfg, default, val_folds, step,
                                  scale=400.0)

    p, y = val_best["p"], val_best["y"]
    bl = baselines(games_df, series_df, rc, cfg, best, val_folds, step)

    # Per-tier breakdown: the aggregate is dominated by grind-league series where OpenDota
    # coverage is known to be incomplete, so it understates performance where it matters.
    coll = val_best["collected"]
    per_tier = {}
    for tier in sorted(set(coll["tier"]), key=lambda t: str(t)):
        m = np.array([t == tier for t in coll["tier"]])
        if m.sum() < 30:
            continue
        pt, yt = p[m], y[m]
        per_tier[str(tier)] = {
            "n": int(m.sum()), "log_loss": log_loss(pt, yt), "brier": brier(pt, yt),
            "accuracy": float(np.mean((pt > 0.5) == (yt > 0.5))),
            "beats_coin_flip": bool(log_loss(pt, yt) < math.log(2)),
        }

    gp_arr, gy_arr, g_temp, g_tiers = evaluate_glicko(games_df, series_df, cfg, best,
                                                      tune_folds, val_folds, step)

    # Glicko-2 drives the headline predictions, so its per-tier behaviour is what matters
    # for a tier-1 LAN like TI — not Elo's.
    per_tier_glicko = {}
    for tier in sorted(set(g_tiers), key=lambda t: str(t)):
        m = np.array([t == tier for t in g_tiers])
        if m.sum() < 30:
            continue
        pt, yt = gp_arr[m], gy_arr[m]
        per_tier_glicko[str(tier)] = {
            "n": int(m.sum()), "log_loss": log_loss(pt, yt), "brier": brier(pt, yt),
            "accuracy": float(np.mean((pt > 0.5) == (yt > 0.5))),
            "beats_coin_flip": bool(log_loss(pt, yt) < math.log(2)),
        }

    report = {
        "protocol": {
            "folds_total": len(folds), "folds_tuning": len(tune_folds),
            "folds_validation": len(val_folds), "step_days": step,
            "note": "tuning and validation folds are disjoint",
        },
        "tuned_params": {
            "k_factor": best.k_factor, "decay_rate_per_week": best.decay_rate_per_week,
            "roster_shock_alpha": best.roster_shock_alpha,
            "tier_weight_unknown": best.tier_weight["unknown"],
            "pred_scale": round(best.pred_scale, 1),
        },
        "elo_validation": {k: v for k, v in val_best.items()
                           if k not in ("p", "y", "folds", "collected")},
        "elo_default_params": {k: v for k, v in val_default.items()
                               if k not in ("p", "y", "folds", "collected")},
        "per_tier": per_tier,
        "per_tier_glicko": per_tier_glicko,
        "glicko2_validation": {
            "n": int(len(gp_arr)),
            "temperature": round(g_temp, 3),
            "log_loss": log_loss(gp_arr, gy_arr) if len(gp_arr) else None,
            "brier": brier(gp_arr, gy_arr) if len(gp_arr) else None,
            "accuracy": float(np.mean((gp_arr > 0.5) == (gy_arr > 0.5))) if len(gp_arr) else None,
        },
        "baselines": bl,
        "brier_decomposition": brier_decomposition(p, y, cfg["validation"]["reliability_bins"]),
        "reliability": reliability_table(p, y, cfg["validation"]["reliability_bins"]),
        "beats_coin_flip": bool(log_loss(p, y) < bl["coin_flip"]["log_loss"]),
        "tuning_trials": sorted(trials, key=lambda t: t["log_loss"])[:15],
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "validation.json").write_text(json.dumps(report, indent=2, default=float))

    console.log("")
    console.log(f"  Elo (tuned)   log-loss {report['elo_validation']['log_loss']:.4f}  "
                f"brier {report['elo_validation']['brier']:.4f}  "
                f"acc {report['elo_validation']['accuracy']:.3f}  n={report['elo_validation']['n']}")
    console.log(f"  Elo (default) log-loss {report['elo_default_params']['log_loss']:.4f}")
    if report["glicko2_validation"]["log_loss"]:
        console.log(f"  Glicko-2      log-loss {report['glicko2_validation']['log_loss']:.4f}  "
                    f"acc {report['glicko2_validation']['accuracy']:.3f}")
    console.log(f"  Coin flip     log-loss {bl['coin_flip']['log_loss']:.4f}")
    console.log(f"  beats coin flip: {report['beats_coin_flip']}")

    require(
        report["beats_coin_flip"],
        "VALIDATION GATE FAILED: the model does not beat a coin flip on held-out series. "
        "Placement probabilities must not be shipped as if they were sound.",
    )
    console.log("[green]gate passed[/]")


if __name__ == "__main__":
    main()
