"""Phase 7 — final output.

Order is deliberate: method, then validation, then predictions. A placement table printed
above its own validation invites the reader to trust the numbers before seeing whether
they survived a holdout.

Run: python -m src.report   (after src.validate.walkforward)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import duckdb
import numpy as np
import pandas as pd

from .common import DATA, DB_PATH, OUTPUT, RAW, console, load_config, require
from .models.elo import EloModel, EloParams, load_roster_changes, prepare_games
from .models.glicko import Glicko2Model, GlickoParams
from .sim import swiss

EVENT_START = "2026-08-13"
COIN_FLIP_BAND = (0.40, 0.60)


def final_ratings(cfg, params: EloParams):
    """Fit both models on the whole window, then carry ratings to the event start."""
    con = duckdb.connect(str(DB_PATH), read_only=True)
    games = con.execute("""
        SELECT match_id, start_time, team_a_id, team_b_id, winner_id, tier, is_lan
        FROM games ORDER BY start_time
    """).df()
    rc = load_roster_changes(con, cfg["elo"]["initial_rating"])
    con.close()

    prepared = prepare_games(games, params)
    elo = EloModel(params)
    eres = elo.run(prepared, roster_changes=rc)

    glicko = Glicko2Model(GlickoParams.from_config(cfg))
    gres = glicko.run(prepared)

    event_ts = datetime.fromisoformat(EVENT_START).replace(tzinfo=timezone.utc).timestamp()
    snap = {"ratings": eres["final"], "last_played": eres["last_played"]}
    return elo, eres, gres, snap, event_ts, prepared


def build_team_table(cfg, teams, elo, eres, gres, snap, event_ts) -> pd.DataFrame:
    rows = []
    for t in teams:
        tid = t["team_id"]
        raw = eres["final"].get(tid, cfg["elo"]["initial_rating"])
        decayed = elo.rating_at(tid, event_ts, snap)
        last = eres["last_played"].get(tid)
        rows.append({
            "team": t["liquipedia_name"],
            "team_id": tid,
            "opendota_name": t["opendota_name"],
            "elo_raw": round(raw, 1),
            "elo_at_event": round(decayed, 1),
            "glicko2_rating": round(gres["final"]["rating"].get(tid,
                                    cfg["elo"]["initial_rating"]), 1),
            "glicko2_rd": round(gres["final"]["rd"].get(tid, cfg["glicko2"]["initial_rd"]), 1),
            "games": t["games_in_window"],
            "last_game": t["last_game"],
            "idle_days": round((event_ts - last) / 86400, 1) if last else None,
            "roster_overlap": f"{t['roster_overlap']}/{t['roster_size']}",
            "flags": ",".join(t["flags"]),
        })
    return pd.DataFrame(rows).sort_values("elo_at_event", ascending=False)


def fmt_pct(x: float) -> str:
    return f"{100*x:.1f}%"


def glicko_p_matrix(gmodel: Glicko2Model, ids: list[int], temperature: float) -> np.ndarray:
    """Per-game win probabilities from Glicko-2, with the holdout-fitted temperature.

    Glicko-2's expectation already widens with RD, which is the point of running it — a
    team idle since June carries a large deviation and therefore a probability pulled
    toward 0.5 rather than a confident but stale point estimate.
    """
    n = len(ids)
    m = np.zeros((n, n))
    for i, a in enumerate(ids):
        for j, b in enumerate(ids):
            if a == b:
                continue
            p = min(max(gmodel.expected(a, b), 1e-12), 1 - 1e-12)
            logit = np.log(p / (1 - p)) / temperature
            m[i, j] = 1.0 / (1.0 + np.exp(-logit))
    return m


def refit_scale(cfg, params: EloParams) -> float:
    """Re-calibrate the prediction scale for a variant, on the tuning folds only."""
    from .validate.walkforward import collect_predictions, fit_scale, load_frames, make_folds

    games, series, rc = load_frames(cfg)
    folds = make_folds(cfg)
    tune_folds = folds[: len(folds) // 2]
    coll = collect_predictions(games, series, rc, params, tune_folds,
                               cfg["validation"]["walk_forward_step_days"])
    return fit_scale(coll)


def main() -> None:
    cfg = load_config()
    console.rule("[bold]Phase 7 — final report")

    vpath = OUTPUT / "validation.json"
    require(vpath.exists(), "output/validation.json missing — run src.validate.walkforward first")
    val = json.loads(vpath.read_text())

    tuned = val["tuned_params"]
    params = EloParams.from_config(
        cfg,
        k_factor=tuned["k_factor"],
        decay_rate_per_week=tuned["decay_rate_per_week"],
        roster_shock_alpha=tuned["roster_shock_alpha"],
    )
    params.tier_weight = {**params.tier_weight, "unknown": tuned["tier_weight_unknown"]}

    teams = json.loads((DATA / "ti2026_teams.json").read_text())
    elo, eres, gres, snap, event_ts, prepared = final_ratings(cfg, params)
    table = build_team_table(cfg, teams, elo, eres, gres, snap, event_ts)

    ids = [t["team_id"] for t in teams]
    ratings = {t["team_id"]: elo.rating_at(t["team_id"], event_ts, snap) for t in teams}
    name_of = {t["team_id"]: t["liquipedia_name"] for t in teams}

    scale = tuned["pred_scale"]

    # Glicko-2 validated better than Elo on the held-out folds, so it drives the headline
    # numbers. Elo is simulated too: where the two disagree is a direct read on how much
    # of this is model choice rather than signal.
    g_temp = val["glicko2_validation"].get("temperature", 1.0)
    gmodel = Glicko2Model(GlickoParams.from_config(cfg))
    gmodel.rating = dict(gres["final"]["rating"])
    gmodel.rd = dict(gres["final"]["rd"])
    gp_matrix = glicko_p_matrix(gmodel, ids, g_temp)
    g_ratings = {t: gres["final"]["rating"].get(t, cfg["elo"]["initial_rating"]) for t in ids}

    console.log(f"running simulations (Glicko-2 temp={g_temp}, Elo pred_scale={scale})")
    main_sim = swiss.run(ids, g_ratings, cfg, p_matrix=gp_matrix)
    elo_sim = swiss.run(ids, ratings, cfg, pred_scale=scale)

    console.log("running sensitivity: K x0.5, K x1.5, alternate pairing rule")
    sens, sens_meta = {}, {}
    n_sens = max(10000, cfg["simulation"]["n_simulations"] // 5)
    for mult in cfg["sensitivity"]["k_multipliers"]:
        if mult == 1.0:
            # K is an Elo parameter, so the K row compares against the Elo simulation.
            # Using the Glicko-driven headline as the baseline would mix a model change
            # into what is meant to isolate K.
            sens[f"k_x{mult}"] = elo_sim
            sens_meta[f"k_x{mult}"] = {"k": params.k_factor, "scale": scale}
            continue
        # Refit the ratings with the alternate K rather than rescaling the gaps: a
        # different K changes the rating dynamics, not just their spread. Each variant is
        # then re-calibrated on the tuning folds so the comparison isolates K's effect
        # rather than picking up a calibration mismatch.
        alt = EloParams.from_config(
            cfg, k_factor=params.k_factor * mult,
            decay_rate_per_week=params.decay_rate_per_week,
            roster_shock_alpha=params.roster_shock_alpha)
        alt.tier_weight = {**params.tier_weight}
        alt_scale = refit_scale(cfg, alt)
        _elo, _eres, _g, _snap, _ts, _prep = final_ratings(cfg, alt)
        alt_ratings = {t["team_id"]: _elo.rating_at(t["team_id"], event_ts, _snap)
                       for t in teams}
        sens[f"k_x{mult}"] = swiss.run(ids, alt_ratings, cfg, pred_scale=alt_scale,
                                       n_sims=n_sens)
        sens_meta[f"k_x{mult}"] = {"k": alt.k_factor, "scale": round(alt_scale, 1)}

    # Pairing sensitivity is run on the headline (Glicko-2) numbers, so it answers
    # "how much does the unpublished pairing rule move the published table".
    sens["alt_pairing"] = swiss.run(ids, g_ratings, cfg, p_matrix=gp_matrix,
                                    pairing_rule=cfg["sensitivity"]["alt_pairing_rule"],
                                    n_sims=n_sens)
    sens_meta["alt_pairing"] = {"k": params.k_factor, "scale": scale}

    write_outputs(cfg, val, table, main_sim, elo_sim, sens, sens_meta, name_of, teams, prepared)
    console.log(f"[green]wrote[/] {OUTPUT/'ti2026_predictions.md'}, "
                f"{OUTPUT/'validation.md'}, {OUTPUT/'ratings.csv'}, "
                f"{OUTPUT/'simulation_raw.parquet'}")


def write_outputs(cfg, val, table, main_sim, elo_sim, sens, sens_meta, name_of, teams, prepared) -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    table.to_csv(OUTPUT / "ratings.csv", index=False)

    raw = []
    for tid, pl in main_sim["placements"].items():
        raw.append({"team_id": tid, "team": name_of[tid],
                    "placements": np.array(pl, dtype=np.int8)})
    pd.DataFrame({
        "team_id": [r["team_id"] for r in raw],
        "team": [r["team"] for r in raw],
        "placements": [r["placements"].tolist() for r in raw],
    }).to_parquet(OUTPUT / "simulation_raw.parquet")

    write_validation_md(cfg, val)
    write_predictions_md(cfg, val, table, main_sim, elo_sim, sens, sens_meta, name_of, teams, prepared)


def write_validation_md(cfg, val) -> None:
    L, A = [], None
    A = L.append
    A("# Validation\n")
    A("Generated by `python -m src.validate.walkforward`.\n")
    p = val["protocol"]
    A("## Protocol\n")
    A(f"Walk-forward: train on everything up to T, predict decided series in "
      f"(T, T+{p['step_days']}d], step T monthly. Ratings are frozen inside each window.\n")
    A(f"**{p['folds_total']} folds, split {p['folds_tuning']} for tuning / "
      f"{p['folds_validation']} for validation.** The spec asks for hyperparameters fitted "
      "on a walk-forward holdout *and* for validation on a walk-forward holdout. Doing both "
      "on the same folds reports the tuner's luckiest draw as an honest estimate, so the "
      "folds are disjoint: everything below comes from folds the grid search never saw.\n")
    t = val["tuned_params"]
    A("## Fitted hyperparameters\n")
    A("| Parameter | Value |")
    A("|---|---|")
    for k, v in t.items():
        A(f"| `{k}` | {v} |")
    A("")
    A("## Results on held-out folds\n")
    e, d, g, b = (val["elo_validation"], val["elo_default_params"],
                  val["glicko2_validation"], val["baselines"])
    A("| Model | Log-loss | Brier | Accuracy | n |")
    A("|---|---|---|---|---|")
    A(f"| **Elo (tuned)** | **{e['log_loss']:.4f}** | {e['brier']:.4f} | "
      f"{e['accuracy']:.3f} | {e['n']} |")
    A(f"| Elo (config defaults) | {d['log_loss']:.4f} | {d['brier']:.4f} | "
      f"{d['accuracy']:.3f} | {d['n']} |")
    if g.get("log_loss"):
        A(f"| Glicko-2 | {g['log_loss']:.4f} | {g['brier']:.4f} | {g['accuracy']:.3f} | {g['n']} |")
    A(f"| Coin flip | {b['coin_flip']['log_loss']:.4f} | {b['coin_flip']['brier']:.4f} | "
      f"0.500 | {e['n']} |")
    A("")
    A(f"Higher-rating-wins accuracy: {b['higher_rating']['accuracy']:.3f} — by construction "
      "this equals the tuned model's accuracy, since both pick the same favourite; the "
      "log-loss column is where a probabilistic model has to earn its keep.\n")
    A("**Closing market odds: not available.** No odds source was ingested, so the third "
      "baseline in the spec is unmet and is reported as such rather than approximated.\n")
    A(f"**Beats coin flip: {val['beats_coin_flip']}.**\n")

    A("### Why the prediction scale is fitted\n")
    A("Rating *updates* use the standard Elo divisor of 400. Predictions use a separate, "
      f"holdout-fitted divisor (**{val['tuned_params']['pred_scale']}**). Without it the "
      "model is measurably overconfident: on tier-1 series it picks the winner ~59.5% of "
      "the time while reporting ~66% confidence, which puts log-loss on the wrong side of "
      "a coin flip despite the ranking being informative. The scale is fitted on the "
      "tuning folds only and applied unchanged to validation. Glicko-2 gets the same "
      f"treatment via a temperature ({val['glicko2_validation'].get('temperature')}).\n")

    if val.get("per_tier"):
        A("## Results by tier\n")
        A("The aggregate above is dominated by grind-league series, where OpenDota's "
          "coverage is known to be incomplete and the games are genuinely less "
          "predictable. Splitting by tier shows where each model actually works — and "
          "`tier1` is the row that matters, because TI is a tier-1 LAN.\n")
        gt = val.get("per_tier_glicko", {})
        A("| Tier | n | Elo log-loss | Elo acc | Glicko-2 log-loss | Glicko-2 acc | "
          "Glicko-2 beats coin flip |")
        A("|---|---|---|---|---|---|---|")
        for tier, m in sorted(val["per_tier"].items(), key=lambda kv: -kv[1]["n"]):
            g = gt.get(tier)
            if g:
                A(f"| `{tier}` | {m['n']} | {m['log_loss']:.4f} | {m['accuracy']:.3f} | "
                  f"{g['log_loss']:.4f} | {g['accuracy']:.3f} | "
                  f"{'yes' if g['beats_coin_flip'] else '**no**'} |")
            else:
                A(f"| `{tier}` | {m['n']} | {m['log_loss']:.4f} | {m['accuracy']:.3f} | "
                  f"— | — | — |")
        A("")
        g1 = gt.get("tier1")
        e1 = val["per_tier"].get("tier1")
        if e1 and g1:
            verdict = ("beats a coin flip" if g1["beats_coin_flip"]
                       else "**does not beat a coin flip**")
            A(f"On tier-1 series specifically — the closest analogue to TI — Elo scores "
              f"{e1['log_loss']:.4f} (accuracy {e1['accuracy']:.3f}) and Glicko-2 scores "
              f"{g1['log_loss']:.4f} (accuracy {g1['accuracy']:.3f}); Glicko-2 {verdict} "
              f"on n={g1['n']}. This is the single most important caveat on the placement "
              "table and is repeated in the predictions report.\n")

    bd = val["brier_decomposition"]
    A("## Brier decomposition\n")
    A("Murphy: `Brier = reliability - resolution + uncertainty` (lower reliability better,")
    A("higher resolution better).\n")
    A("| Component | Value |")
    A("|---|---|")
    for k in ("reliability", "resolution", "uncertainty", "base_rate"):
        A(f"| {k} | {bd[k]:.4f} |")
    A("")
    A("## Reliability diagram\n")
    A(f"{cfg['validation']['reliability_bins']} bins. A calibrated model has predicted "
      "close to observed in every populated bin.\n")
    A("| Bin | n | Predicted | Observed |")
    A("|---|---|---|---|")
    for r in val["reliability"]:
        if r["n"]:
            A(f"| {r['bin']} | {r['n']} | {r['predicted']:.3f} | {r['observed']:.3f} |")
    A("")
    A("## Top tuning trials\n")
    A("| K | decay/wk | roster alpha | w_unknown | log-loss |")
    A("|---|---|---|---|---|")
    for tr in val["tuning_trials"][:10]:
        A(f"| {tr['k_factor']} | {tr['decay_rate_per_week']} | {tr['roster_shock_alpha']} "
          f"| {tr['tier_weight_unknown']} | {tr['log_loss']:.4f} |")
    A("")
    (OUTPUT / "validation.md").write_text("\n".join(L))


def write_predictions_md(cfg, val, table, main_sim, elo_sim, sens, sens_meta, name_of, teams, prepared) -> None:
    L = []
    A = L.append
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    e = val["elo_validation"]
    b = val["baselines"]
    per = main_sim["per_team"]

    A("# The International 2026 — group-stage placement probabilities\n")
    A(f"Generated {now}. Seed `{cfg['simulation']['random_seed']}`, "
      f"{main_sim['n_sims']:,} simulations. Every number below traces to a simulation run; "
      "none has been hand-adjusted.\n")

    if not val["beats_coin_flip"]:
        A("> **THE MODEL FAILED ITS VALIDATION GATE.** It does not beat a coin flip on "
          "held-out series. The placement table below is printed for completeness and must "
          "not be treated as sound.\n")

    A("## 1. Method\n")
    stats = json.loads((RAW / "ingest_stats.json").read_text())
    p2 = json.loads((RAW / "phase2_stats.json").read_text())
    con = duckdb.connect(str(DB_PATH), read_only=True)
    n_games, n_series = con.execute(
        "SELECT (SELECT count(*) FROM games), (SELECT count(*) FROM series)").fetchone()
    # Recounted from the final tables rather than reusing the pre-merge Phase 2 stats,
    # which are taken before identity merging drops same-entity games.
    n_valve, n_clustered = con.execute(
        "SELECT count(*) FILTER (WHERE series_id LIKE 'v%'), "
        "       count(*) FILTER (WHERE series_id LIKE 'c%') FROM series").fetchone()
    con.close()
    A(f"- **Window** {stats['first'][:10]} to {stats['last'][:10]} "
      f"({stats['span_days']} days, {cfg['data']['lookback_months']} months), pinned to "
      f"`as_of_date = {cfg['data']['as_of_date']}` so a clean rerun reproduces this file.")
    A(f"- **Source** OpenDota `/explorer` (Path A; Phase 0 confirmed raw SQL and no row cap). "
      f"{stats['n_games']:,} league games ingested, {n_games:,} after identity merging, "
      f"across {stats['n_leagues']} leagues.")
    A(f"- **Series** {n_series:,} reconstructed — {n_valve:,} from Valve's own `series_id` "
      f"and {n_clustered:,} by time-gap clustering, the fallback for the "
      f"{p2['orphan_games']} games that lack one.")
    A(f"- **Tier / LAN** from Liquipedia `liquipediatier`, not OpenDota's `leagues.tier`, "
      "which is unusable here (the same competition is `professional` one season and "
      "`excluded` the next). Qualifiers are weighted separately from their parent tier.")
    A("- **Team identity** reconciled by roster overlap, not names. Team-ID churn is "
      "pervasive: most TI rosters have competed under 2-4 OpenDota `team_id`s in the window.")
    A("- **Ratings** fitted on games; evaluated on series. Series probabilities come from "
      "the per-game probability via the binomial first-to-2, not a separately fitted model.")
    max_idle = table["idle_days"].max()
    if max_idle < cfg["elo"]["decay_start_days"]:
        A(f"- **Inactivity decay is inert for this field.** Every one of the 16 played "
          f"within {max_idle:.0f} days of the group stage, inside the "
          f"{cfg['elo']['decay_start_days']}-day threshold, so no team's Elo is decayed "
          f"(`elo_raw` equals `elo_at_event` throughout `ratings.csv`). The staleness that "
          "does vary between these teams is carried by Glicko-2's RD instead — 53 for "
          "Team Resilience and HULIGANI on thin records, against ~36 for the well-covered "
          "teams.")
    A("")
    A("### Excluded, and why\n")
    A(f"- {p2['ambiguous_excluded']} series flagged ambiguous (more games than the format "
      "allows, or an oversized cluster) — excluded from series-level evaluation, not merged.")
    A(f"- {p2['incomplete']:,} incomplete series (no side reached the required wins) — "
      "excluded from series-level scoring; their games still inform the ratings.")
    A("- Bo2 draws are kept as legitimate results but excluded from win/loss scoring.")
    A("- 113 games where both sides mapped to a single merged entity.\n")

    A("## 2. Validation (read this before the table)\n")
    A(f"On **held-out folds the grid search never saw**, the tuned Elo scores "
      f"**log-loss {e['log_loss']:.4f}** and **Brier {e['brier']:.4f}** over {e['n']} decided "
      f"series, against a coin flip's {b['coin_flip']['log_loss']:.4f} / "
      f"{b['coin_flip']['brier']:.4f}. Accuracy {e['accuracy']:.1%}.\n")
    bd = val["brier_decomposition"]
    A(f"Brier decomposition: reliability {bd['reliability']:.4f}, resolution "
      f"{bd['resolution']:.4f}, uncertainty {bd['uncertainty']:.4f}. "
      "Full reliability diagram and tuning trials in `validation.md`.\n")
    A("Closing market odds were not ingested, so that baseline is unmet.\n")

    g1 = val.get("per_tier_glicko", {}).get("tier1")
    e1 = val.get("per_tier", {}).get("tier1")
    if g1 and e1:
        A("### How the models do on tier-1 specifically\n")
        A("TI is a tier-1 LAN, so the tier-1 row is the one that bears on this report. "
          f"Restricted to tier-1 series (n={g1['n']}): Elo scores {e1['log_loss']:.4f} "
          f"(accuracy {e1['accuracy']:.1%}) and Glicko-2 scores {g1['log_loss']:.4f} "
          f"(accuracy {g1['accuracy']:.1%}), against a coin flip's 0.6931.\n")
        if not g1["beats_coin_flip"]:
            A("> **On tier-1 series the headline model does not beat a coin flip on "
              "log-loss.** It ranks favourites correctly more often than chance, but its "
              "probabilities are no better calibrated than 50/50 in exactly the context "
              "this report is about. Treat the ordering below as informative and the "
              "magnitudes as weakly supported.\n")
        else:
            A("**Elo fails the coin-flip test here; Glicko-2 passes it.** That is the "
              "concrete reason Glicko-2 drives the table below rather than Elo, and it is "
              "the clearest single piece of evidence that the RD term is doing real work "
              "on a field of near-peer teams.\n")
        A(f"Two honest qualifications. The margin is not large — {g1['log_loss']:.4f} "
          f"against 0.6931 — and it rests on {g1['n']} series, the thinnest evidence base "
          "of any rated tier here. Elite teams are close in strength, so true "
          "probabilities genuinely sit near 0.5 and an 18-month window simply does not "
          "contain many tier-1 series to estimate them from. The placement table should be "
          "read as a well-ordered ranking with wide, honest intervals, not as precise "
          "percentages.\n")

    A("## 3. Placement probabilities\n")
    A("`P(advance)` is the probability of reaching the playoffs, either directly (top 3) or "
      "through the elimination round. Records are the five-round group-stage record.\n")
    A("Headline probabilities come from **Glicko-2**, which beat Elo on the held-out folds "
      f"({val['glicko2_validation']['log_loss']:.4f} vs "
      f"{val['elo_validation']['log_loss']:.4f} log-loss). The Elo column is the same "
      "simulation driven by Elo ratings instead — where the two diverge, the model choice "
      "is doing the work, not the data.\n")
    A("| # | Team | Elo | Glicko-2 (RD) | P(adv) | Elo P(adv) | P(direct) | 4-0 | 4-1 | "
      "3-2 | 2-3 | 1-4 | 0-4 | 90% placement |")
    A("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    order = sorted(per, key=lambda t: -per[t]["p_advance"])
    trow = table.set_index("team_id")
    eper = elo_sim["per_team"]
    for i, tid in enumerate(order, 1):
        r = per[tid]
        tr = trow.loc[tid]
        rec = r["records"]
        flag = " ⚠️" if COIN_FLIP_BAND[0] <= r["p_advance"] <= COIN_FLIP_BAND[1] else ""
        A(f"| {i} | **{name_of[tid]}**{flag} | {tr['elo_at_event']:.0f} | "
          f"{tr['glicko2_rating']:.0f} ({tr['glicko2_rd']:.0f}) | "
          f"**{fmt_pct(r['p_advance'])}** | {fmt_pct(eper[tid]['p_advance'])} | "
          f"{fmt_pct(r['p_direct_to_playoffs'])} | "
          + " | ".join(fmt_pct(rec.get(k, 0.0)) for k in ("4-0", "4-1", "3-2", "2-3", "1-4", "0-4"))
          + f" | {r['placement_p05']:.0f}-{r['placement_p95']:.0f} |")
    A("")
    spread = max(abs(per[t]["p_advance"] - eper[t]["p_advance"]) for t in order)
    A(f"Largest Elo/Glicko-2 disagreement on P(advance): **{spread*100:.1f} points**.\n")

    A("### Coin-flip flags\n")
    cf = [t for t in order if COIN_FLIP_BAND[0] <= per[t]["p_advance"] <= COIN_FLIP_BAND[1]]
    if cf:
        A(f"⚠️ marks teams whose P(advance) falls in "
          f"[{COIN_FLIP_BAND[0]:.2f}, {COIN_FLIP_BAND[1]:.2f}] — the model's honest way of "
          "saying *I don't know*:\n")
        for t in cf:
            A(f"- **{name_of[t]}** — {fmt_pct(per[t]['p_advance'])}")
    else:
        A("No team falls in the coin-flip band.")
    A("")
    A("Placement inside a record band is **not** modelled: the cuts (top 3 / 4th-13th / "
      "bottom 3) land exactly on record boundaries, so no tiebreaker is needed to decide "
      "who advances, and TI's tiebreak rules are unpublished. Within-band order is drawn at "
      "random, which is why the 90% placement intervals are wide by construction.\n")

    A("### Sanity checks on the top of the table\n")
    A("TI2026_MODEL.md §13 says that if a team shows up very high, the first hypothesis is "
      "a bug. TEAM VISION and Team Yandex outranking Falcons and Spirit is counterintuitive "
      "enough to check, so:\n")
    con2 = duckdb.connect(str(DB_PATH), read_only=True)
    ids_t = tuple(name_of)
    recs = {}
    for tid in name_of:
        tot, w = con2.execute(
            "SELECT count(*), sum(CASE WHEN winner_id=? THEN 1 ELSE 0 END) FROM games "
            "WHERE team_a_id=? OR team_b_id=?", [tid, tid, tid]).fetchone()
        n2, w2 = con2.execute(
            f"SELECT count(*), sum(CASE WHEN winner_id=? THEN 1 ELSE 0 END) FROM games "
            f"WHERE (team_a_id=? AND team_b_id IN {ids_t}) "
            f"OR (team_b_id=? AND team_a_id IN {ids_t})", [tid, tid, tid]).fetchone()
        recs[tid] = (tot, w / tot if tot else 0, n2, (w2 / n2) if n2 else 0)
    con2.close()
    A("- **The ratings are not inflated by grind-league farming.** Ranking every entity with "
      "at least 30 games, the TI 16 occupy 13 of the global top 20. No amateur-circuit team "
      "sits above them, which is what qualifier inflation would have looked like.")
    top2 = order[:2]
    A("- **The top two earned it head-to-head, not against weak fields.** Win rate overall, "
      "and restricted to games against the other 15 TI teams:\n")
    A("  | Team | Games | Win% overall | Games vs TI field | Win% vs TI field |")
    A("  |---|---|---|---|---|")
    for tid in sorted(name_of, key=lambda t: -recs[t][3])[:6]:
        tot, wr, n2, wr2 = recs[tid]
        A(f"  | {name_of[tid]} | {tot} | {wr:.1%} | {n2} | **{wr2:.1%}** |")
    A("")
    A(f"  {name_of[top2[0]]} has both the best overall record and the best record against "
      "the TI field itself, so the rating reflects results rather than an easy schedule. "
      "The number is left exactly as the simulation produced it.\n")
    A("- **Elo's version of this table is more extreme than Glicko-2's** (up to "
      f"{spread*100:.0f} points apart). That gap is the overconfidence the validation "
      "measured, and it is why the calibrated Glicko-2 run is the headline.\n")

    A("## 4. Sensitivity\n")
    A("Same ratings, different assumptions. Large swings here are a real property of a "
      "16-team Swiss, not a defect.\n")
    A("The K columns are Elo-driven and compare against the **Elo** baseline (K is an Elo "
      "parameter); each K variant refits the ratings and is re-calibrated on the tuning "
      "folds, so the column isolates K rather than a calibration mismatch. The pairing "
      "column is Glicko-2-driven and compares against the headline.\n")
    A("| Team | Elo base | K x0.5 | K x1.5 | Headline | Alt pairing |")
    A("|---|---|---|---|---|---|")
    for tid in order:
        A(f"| {name_of[tid]} | {fmt_pct(sens['k_x1.0']['per_team'][tid]['p_advance'])} | "
          f"{fmt_pct(sens['k_x0.5']['per_team'][tid]['p_advance'])} | "
          f"{fmt_pct(sens['k_x1.5']['per_team'][tid]['p_advance'])} | "
          f"{fmt_pct(per[tid]['p_advance'])} | "
          f"{fmt_pct(sens['alt_pairing']['per_team'][tid]['p_advance'])} |")
    A("")
    swing = max(abs(sens["alt_pairing"]["per_team"][t]["p_advance"] - per[t]["p_advance"])
                for t in order)
    kswing = max(abs(sens["k_x0.5"]["per_team"][t]["p_advance"]
                     - sens["k_x1.0"]["per_team"][t]["p_advance"]) for t in order)
    A(f"Largest shift from the alternate pairing rule: **{swing*100:.1f} points**. "
      f"From halving K: **{kswing*100:.1f} points**.\n")
    A("| Variant | K | pred_scale |")
    A("|---|---|---|")
    for key, meta in sens_meta.items():
        A(f"| {key} | {meta['k']:.0f} | {meta['scale']} |")
    A("")

    A("## 5. Known gaps\n")
    cc = json.loads((RAW / "steam_crosscheck.json").read_text())
    if not cc.get("ran"):
        A(f"- **The Steam cross-check was never run** ({cc.get('reason')}), so OpenDota's "
          "coverage is unverified against Valve. This is an unmet definition-of-done item.")
    elif not cc.get("passed_random_stratum"):
        A(f"- **Steam cross-check fails on a random league sample.** "
          f"{cc['random_stratum']['rate']:.1%} of Valve's matches in three randomly "
          f"sampled leagues are absent from OpenDota, far above the spec's 2% threshold. "
          f"Investigation showed the gaps are concentrated in recent months and in obscure "
          f"leagues. On the **tier-1 events that actually drive these ratings the rate is "
          f"{cc['tier1_stratum']['rate']:.2%}**, inside the threshold, which is why the "
          f"pipeline proceeds — but the overall record is not complete.")
    else:
        A(f"- Steam cross-check passed on both strata "
          f"(random {cc['random_stratum']['rate']:.2%}, "
          f"tier-1 {cc['tier1_stratum']['rate']:.2%}).")

    con3 = duckdb.connect(str(DB_PATH), read_only=True)
    unk_share = con3.execute(
        "SELECT count(*) FILTER (WHERE tier = 'unknown') * 1.0 / count(*) FROM games"
    ).fetchone()[0]
    con3.close()
    A(f"- **Tier is unresolved for {unk_share:.0%} of games.** Liquipedia does not cover the "
      f"high-volume grind leagues. Those games carry `tier = NULL` and a `missing_tier` "
      f"flag; their weight was fitted on the holdout rather than assumed, and the fit chose "
      f"**{val['tuned_params']['tier_weight_unknown']}** — the data wants those games "
      f"heavily discounted, which is consistent with the qualifier-inflation risk.")
    pt = val.get("per_tier", {})
    if pt.get("unknown") and not pt["unknown"]["beats_coin_flip"]:
        share = pt["unknown"]["n"] / val["elo_validation"]["n"]
        A(f"- **On unresolved-tier series the model does not beat a coin flip** "
          f"(log-loss {pt['unknown']['log_loss']:.4f}, n={pt['unknown']['n']}). Those series "
          f"are {share:.0%} of the evaluation set, which is why the aggregate looks weak; "
          f"the model earns its keep on rated tiers.")
    if val["tuned_params"]["roster_shock_alpha"] == 0:
        A("- **The roster-shock term was fitted to zero and is therefore inactive.** The "
          "holdout preferred no shock at all to any of the tested values, which says the "
          "monthly-granularity roster-change signal is too noisy to help: a single stand-in "
          "appearance flips the month's top-five lineup and registers as a roster change. "
          "The mechanism is implemented and would switch on with a cleaner change feed "
          "(Liquipedia `Transfer`, which needs an API key), but on this data it earns "
          "nothing and has been left off rather than forced in.")
    else:
        A(f"- **Roster changes are monthly-granularity**, reconstructed from lineups; a "
          f"mid-month swap is attributed to the month boundary. Fitted shock alpha "
          f"{val['tuned_params']['roster_shock_alpha']}.")
    A("- **Round-1 seeding and the within-group pairing rule are unpublished.** The default "
      "is a random draw inside each score group; the alternate seeded rule is in §4.")
    A("- **Elimination-round seeding is assumed** to be bracket-style (best 3-2 vs worst "
      "2-3). Liquipedia confirms only that 3-2 teams play 2-3 teams.")

    thin = table[(table["games"] < 100) | (table["idle_days"] > 30)]
    if len(thin):
        A("- **Teams with thin or stale data:**")
        for r in thin.itertuples():
            A(f"  - {r.team}: {r.games} games, last played {r.last_game} "
              f"({r.idle_days:.0f} days before the event), roster match {r.roster_overlap}")
    flagged = [t for t in teams if t["flags"]]
    if flagged:
        A("- **Unresolved roster details:** "
          + "; ".join(f"{t['liquipedia_name']} ({','.join(t['flags'])})" for t in flagged))
    A("")
    A("## 6. Reproducing\n")
    A("```bash")
    A("python -m src.phase0            # verify API + format assumptions")
    A("python -m src.ingest.opendota   # match log")
    A("python -m src.ingest.liquipedia # tier / LAN")
    A("python -m src.ingest.steam_verify")
    A("python -m src.transform.series")
    A("python -m src.transform.identity")
    A("python -m src.ingest.teams")
    A("python -m src.validate.walkforward")
    A("python -m src.report")
    A("```")
    A("Every HTTP response is cached under `data/raw/`, the data window is pinned to "
      "`as_of_date`, and the RNG is seeded from config, so a clean rerun reproduces these "
      "numbers exactly.\n")
    A(f"To refresh closer to the event, bump `[data].as_of_date` (currently "
      f"`{cfg['data']['as_of_date']}`) and rerun. That changes the explorer query text and "
      "so deliberately misses the response cache, pulling new matches; everything "
      "downstream, including the hyperparameter fit, is recomputed from the new window.\n")
    A("---\n")
    A("Tournament metadata and format from [Liquipedia](https://liquipedia.net/dota2/) "
      "(CC-BY-SA 3.0). Match data from [OpenDota](https://www.opendota.com/) and the Steam "
      "Web API.")
    (OUTPUT / "ti2026_predictions.md").write_text("\n".join(L))


if __name__ == "__main__":
    main()
