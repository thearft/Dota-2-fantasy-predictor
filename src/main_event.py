"""Main-event predictions — ratings refreshed through the group stage, then the bracket.

This is the group-stage pipeline pointed at a different question. Everything upstream is
reused unchanged: the same ingest, the same identity reconciliation, the same two rating
models, the same walk-forward gate. Only two things differ.

  1. The rating window now runs through 2026-08-16, so all 44 group-stage series — the
     single most relevant block of evidence about this field — are inside it.
  2. The Swiss simulation is replaced by the published double-elimination bracket.

The group stage also produced a free out-of-sample test the group-stage report could not
have: 44 tier-1 Bo3s between exactly these teams, played after the ratings that predicted
them were frozen. `--score-groupstage` scores the shipped prediction against what happened.

Run: python -m src.main_event        (after src.validate.walkforward)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np

import duckdb

from .common import DATA, DB_PATH, OUTPUT, console, load_config, require
from .models.elo import EloModel, EloParams, load_roster_changes, prepare_games
from .models.glicko import Glicko2Model, GlickoParams
from .report import final_ratings, glicko_p_matrix
from .sim import bracket

RECENT_FORM_DAYS = 90


def resolve_seeding(cfg, teams) -> tuple[list[int], dict[int, str]]:
    """Map the published seat order to team ids. Fails loudly on any unmatched name."""
    by_name = {t["liquipedia_name"]: t["team_id"] for t in teams}
    seats = cfg["main_event"]["seeding"]
    missing = [n for n in seats if n not in by_name]
    require(not missing, f"main-event seeding names not found in ti2026_teams.json: {missing}")
    ids = [by_name[n] for n in seats]
    require(len(set(ids)) == 8, "the eight seeded teams must be distinct")
    return ids, {by_name[n]: n for n in seats}


def recent_form_ratings(cfg, params: EloParams, since_ts: float):
    """Refit both models on a short trailing window only.

    The headline ratings are fitted on eighteen months, which is what the walk-forward gate
    validated — but it also means 44 group-stage series move them only a little. Nigma
    Galaxy went 4-1 and still rates last of the eight; Team Yandex went 3-3 and still rates
    third. That tension is real and is not something to average away quietly, so it gets
    its own column: the same machinery, fitted on the last `RECENT_FORM_DAYS` days, where
    the group stage is a large share of every team's record.

    This variant is deliberately *not* validated — a 90-day window leaves too few series per
    team to fit anything on — so it is reported as a bound on the disagreement, never as the
    headline.
    """
    con = duckdb.connect(str(DB_PATH), read_only=True)
    games = con.execute("""
        SELECT match_id, start_time, team_a_id, team_b_id, winner_id, tier, is_lan
        FROM games WHERE epoch(start_time) >= ? ORDER BY start_time
    """, [since_ts]).df()
    rc = load_roster_changes(con, cfg["elo"]["initial_rating"])
    con.close()
    require(len(games) > 500, f"recent-form window holds only {len(games)} games")

    prepared = prepare_games(games, params)
    elo = EloModel(params)
    eres = elo.run(prepared, roster_changes=rc)
    gres = Glicko2Model(GlickoParams.from_config(cfg)).run(prepared)
    return eres, gres, len(games)


def main() -> None:
    cfg = load_config()
    console.rule("[bold]Main event — 8-team double elimination")

    me = cfg["main_event"]
    require(me.get("format_confirmed") is True,
            "config [main_event].format_confirmed is not true — refusing to simulate")

    vpath = OUTPUT / "validation.json"
    require(vpath.exists(), "output/validation.json missing — run src.validate.walkforward")
    val = json.loads(vpath.read_text())
    tuned = val["tuned_params"]

    params = EloParams.from_config(
        cfg, k_factor=tuned["k_factor"],
        decay_rate_per_week=tuned["decay_rate_per_week"],
        roster_shock_alpha=tuned["roster_shock_alpha"])
    params.tier_weight = {**params.tier_weight, "unknown": tuned["tier_weight_unknown"]}

    teams = json.loads((DATA / "ti2026_teams.json").read_text())
    seeding, name_of = resolve_seeding(cfg, teams)

    elo, eres, gres, snap, _ts, prepared = final_ratings(cfg, params)
    event_ts = datetime.fromisoformat(me["event_start"]).replace(tzinfo=timezone.utc).timestamp()

    ids = list(seeding)
    g_temp = val["glicko2_validation"].get("temperature", 1.0)
    gmodel = Glicko2Model(GlickoParams.from_config(cfg))
    gmodel.rating = dict(gres["final"]["rating"])
    gmodel.rd = dict(gres["final"]["rd"])
    gp = glicko_p_matrix(gmodel, ids, g_temp)

    # Elo counterpart, on the same bracket, as the model-choice sensitivity.
    elo_r = {t: elo.rating_at(t, event_ts, snap) for t in ids}
    scale = tuned["pred_scale"]
    ep = np.zeros((8, 8))
    for i, a in enumerate(ids):
        for j, b in enumerate(ids):
            if a != b:
                ep[i, j] = 1.0 / (1.0 + 10.0 ** (-(elo_r[a] - elo_r[b]) / scale))

    n = cfg["simulation"]["n_simulations"]
    seed = cfg["simulation"]["random_seed"]
    console.log(f"simulating {n:,} brackets (Glicko-2 temp={g_temp}, Elo scale={scale})")
    main_sim = bracket.run(seeding, gp, ids, n_sims=n, seed=seed)
    elo_sim = bracket.run(seeding, ep, ids, n_sims=n, seed=seed)

    since = event_ts - RECENT_FORM_DAYS * 86400
    _reres, rgres, n_recent = recent_form_ratings(cfg, params, since)
    console.log(f"recent-form variant: refitting on {n_recent:,} games from the last "
                f"{RECENT_FORM_DAYS} days")
    rmodel = Glicko2Model(GlickoParams.from_config(cfg))
    rmodel.rating = dict(rgres["final"]["rating"])
    rmodel.rd = dict(rgres["final"]["rd"])
    recent_sim = bracket.run(seeding, glicko_p_matrix(rmodel, ids, g_temp), ids,
                             n_sims=max(20000, n // 5), seed=seed)

    payload = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of_date": cfg["data"]["as_of_date"],
        "seeding": [{"seat": i, "team_id": t, "team": name_of[t]} for i, t in enumerate(seeding)],
        "glicko_temperature": g_temp,
        "elo_pred_scale": scale,
        "ratings": {str(t): {"glicko2": round(gres["final"]["rating"].get(t, 1500.0), 1),
                             "glicko2_rd": round(gres["final"]["rd"].get(t, 350.0), 1),
                             "elo": round(elo_r[t], 1),
                             "glicko2_recent": round(rgres["final"]["rating"].get(t, 1500.0), 1),
                             "glicko2_recent_rd": round(rgres["final"]["rd"].get(t, 350.0), 1),
                             "team": name_of[t]} for t in ids},
        "headline": {str(t): v for t, v in main_sim["per_team"].items()},
        "elo_variant": {str(t): v for t, v in elo_sim["per_team"].items()},
        "recent_form_variant": {str(t): v for t, v in recent_sim["per_team"].items()},
        "recent_form_days": RECENT_FORM_DAYS,
        "recent_form_games": n_recent,
        "slot_winner_counts": {s: {str(k): v for k, v in c.items()}
                               for s, c in main_sim["slot_winner_counts"].items()},
        "slot_pairing_counts": main_sim["slot_pairing_counts"],
        "n_sims": n,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "main_event_sim.json").write_text(json.dumps(payload, indent=2, default=float))
    console.log(f"[green]wrote[/] {OUTPUT/'main_event_sim.json'}")

    console.log("")
    rows = sorted(ids, key=lambda t: -main_sim["per_team"][t]["p_champion"])
    console.log(f"  {'team':<18}{'Glicko2':>9}{'champ':>8}{'GF':>8}{'top3':>8}{'E[matches]':>12}")
    for t in rows:
        r = main_sim["per_team"][t]
        console.log(f"  {name_of[t]:<18}{gres['final']['rating'].get(t,1500):>9.0f}"
                    f"{r['p_champion']:>8.1%}{r['p_grand_final']:>8.1%}"
                    f"{r['p_top3']:>8.1%}{r['exp_matches']:>12.2f}")


if __name__ == "__main__":
    main()
