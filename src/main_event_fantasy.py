"""Main-event fantasy — which team to put in each banner slot.

Three things make this a different problem from the group-stage fantasy picker:

  1. **Only eight of the sixteen teams still exist.** A slot filled with an eliminated team
     scores zero, which is a larger effect than any stat rate.
  2. **The banner changed.** The main-event banner carries five emblems per slot, not three,
     and only stats present on the banner score at all — so the banner *is* the scoring
     function.
  3. **The event has been played.** 109 fully parsed games of these exact players, on this
     patch, against this field, beat a 200-day historical window spanning other patches.

## The scoring rule, quoted from the in-client glossary

    "For each role, each player's score is calculated individually in every game they
     participate in. Players receive points only for the stats present on their War Banner,
     amplified if any of the conditions of your coach Titles are met. We then average the
     score of all players for a role and use that to decide the final score for a game. The
     top two scoring games within a series are used to get the role's final score for the
     match. If a role participates in more than one series in a period, the best scoring
     series will be used."

That last sentence dominates everything. A period's score is **not** a running total — only
the single best series counts. Under a running total, expected matches matters linearly and
the teams going deepest win every slot; under best-series it is nearly worthless and
per-series rate is almost everything. The two readings disagree about two of the three slots.
`[main_event_fantasy.scoring].period_rule` selects it and the alternative is always computed
alongside, because the difference is the most important number in this file.

The averaging is the other easy thing to get backwards: the role's players are averaged
**per game**, and only then are the two best games chosen. Taking each player's own best
games and combining afterwards optimises the pair twice and inflates every duo.

Run: python -m src.main_event_fantasy   (after src.main_event)
"""
from __future__ import annotations

import collections
import json
import math
import statistics

import numpy as np

from .common import DATA, OUTPUT, console, load_config, load_env, opendota_explorer, require
from .fantasy import rosters_with_roles, assign_accounts
from .ingest.groupstage import LEAGUE_ID

ROLES = {"core": (1, 3), "mid": (2,), "support": (4, 5)}
DRAWS = 200_000


# ---------------------------------------------------------------- data


def fetch_player_games(cfg, env) -> list[dict]:
    """Every player-game of the event, with each banner stat as its own column."""
    sql = f"""
    SELECT pm.match_id, m.series_id, pm.account_id, pm.hero_id, m.duration,
           CASE WHEN pm.player_slot < 128 THEN m.radiant_team_id ELSE m.dire_team_id END AS team_id,
           CASE WHEN (pm.player_slot < 128) = m.radiant_win THEN 1 ELSE 0 END AS won,
           pm.kills, pm.deaths, pm.assists, pm.last_hits, pm.denies,
           pm.gold_per_min, pm.teamfight_participation, pm.stuns,
           pm.towers_killed, pm.roshans_killed, pm.firstblood_claimed,
           pm.obs_placed, pm.camps_stacked, pm.rune_pickups,
           COALESCE((pm.item_uses::jsonb->>'smoke_of_deceit')::int,0) AS smokes,
           COALESCE((pm.item_uses::jsonb->>'madstone_bundle')::int,0) AS madstones,
           COALESCE((pm.killed::jsonb->>'npc_dota_courier')::int,0)   AS courier,
           COALESCE((pm.item_uses::jsonb->>'famango')::int,0)
           + COALESCE((pm.item_uses::jsonb->>'great_famango')::int,0)
           + COALESCE((pm.item_uses::jsonb->>'greater_famango')::int,0) AS lotuses
    FROM player_matches pm JOIN matches m ON m.match_id = pm.match_id
    WHERE m.leagueid = {LEAGUE_ID}
    """
    rows = opendota_explorer(sql, cfg, env, label="ti2026_player_games")
    require(len(rows) % 10 == 0, f"{len(rows)} player-games is not a multiple of 10")
    return rows


def stat_values(r: dict, pts: dict) -> dict[str, float]:
    """Raw fantasy points for each stat at a 100% emblem, before banner multipliers.

    Values transcribed from the in-client glossary; see docs/MAIN_EVENT.md §4.
    """
    return {
        "kills":      pts["kills"] * r["kills"],
        "deaths":     pts["deaths_base"] - pts["deaths_per"] * r["deaths"],
        "creeps":     pts["creeps"] * (r["last_hits"] + r["denies"]),
        "gpm":        pts["gpm"] * r["gold_per_min"],
        "madstones":  pts["madstones"] * r["madstones"],
        "towers":     pts["towers"] * r["towers_killed"],
        "wards":      pts["wards"] * r["obs_placed"],
        "stacks":     pts["stacks"] * r["camps_stacked"],
        "runes":      pts["runes"] * r["rune_pickups"],
        "lotuses":    pts["lotuses"] * r["lotuses"],
        "smokes":     pts["smokes"] * r["smokes"],
        "teamfight":  pts["teamfight"] * float(r["teamfight_participation"] or 0.0),
        "stuns":      pts["stuns"] * float(r["stuns"] or 0.0),
        "firstblood": pts["firstblood"] * r["firstblood_claimed"],
        "roshan":     pts["roshan"] * r["roshans_killed"],
        "courier":    pts["courier"] * r["courier"],
    }


def resolve_rosters(cfg, env, games):
    """(team, role) -> account_id, corrected against who actually played at the event."""
    rosters = rosters_with_roles(cfg)
    teams = json.loads((DATA / "ti2026_teams.json").read_text())
    team_entity = {t["liquipedia_name"]: t["team_id"] for t in teams}
    np_name = {int(r["account_id"]): r["name"] for r in opendota_explorer(
        "SELECT account_id, name FROM notable_players WHERE name IS NOT NULL",
        cfg, env, label="notable_players")}
    core_is_current = {t["liquipedia_name"]: t["roster_overlap"] == t["roster_size"]
                       for t in teams}
    resolved, unresolved, _notes = assign_accounts(
        rosters, cfg, team_entity, np_name=np_name, core_is_current=core_is_current)
    require(not unresolved, f"unresolved roster slots: {unresolved}")

    played = {r["account_id"] for r in games}
    team_of = {r["account_id"]: r["team_id"] for r in games}
    canon = {int(k): int(v) for k, v in
             json.loads((DATA / "team_identity.json").read_text()).items()}
    ghosts = [(t, r) for (t, r), a in resolved.items() if a not in played]
    unlisted = [a for a in played if a not in set(resolved.values())]
    require(len(ghosts) == len(unlisted),
            "roster drift is not a clean one-for-one swap — resolve it by hand rather than "
            "guessing which substitute took which role")
    for (team, role), acct in list(resolved.items()):
        if acct in played:
            continue
        for a in list(unlisted):
            if canon.get(team_of[a], team_of[a]) == team_entity[team]:
                console.log(f"  [yellow]substitution[/] {team} role {role}: "
                            f"{np_name.get(acct, acct)} -> {np_name.get(a, a)}")
                resolved[(team, role)] = a
                unlisted.remove(a)
                break
    require(not unlisted, f"could not place substitutes: {unlisted}")
    return resolved, rosters, team_entity, np_name


# ---------------------------------------------------------------- estimation


def glicko_expected(ra, rda, rb, rdb) -> float:
    q = math.log(10) / 400.0
    g = 1.0 / math.sqrt(1.0 + 3.0 * q * q * (rda**2 + rdb**2) / (math.pi**2))
    return 1.0 / (1.0 + 10.0 ** (-g * (ra - rb) / 400.0))


def temper(p: float, t: float) -> float:
    p = min(max(p, 1e-12), 1 - 1e-12)
    return 1.0 / (1.0 + math.exp(-math.log(p / (1 - p)) / t))


def form_adjustment(s_win: float, s_loss: float, w_gs: float, w_me: float) -> float:
    """Correct a group-stage rate for the opposition the main event actually presents.

    Fantasy output is conditional on winning: a won game is worth 12-18% more than a lost
    one. A team's observed rate therefore embeds its group-stage win rate, which was earned
    partly against teams now eliminated. Re-mixing the measured win-game and loss-game rates
    at the expected main-event win rate is the difference between projecting a team's *form*
    and projecting its *schedule*.
    """
    denom = w_gs * s_win + (1 - w_gs) * s_loss
    return (w_me * s_win + (1 - w_me) * s_loss) / denom if denom else 1.0


def shrink_components(per_unit: dict) -> tuple[float, float, float]:
    """Empirical-Bayes variance components over the candidate pool.

    w = tau^2 / (tau^2 + sigma^2/n). Returns (tau^2, sigma^2, pool mean).
    """
    means = {k: float(np.mean(v)) for k, v in per_unit.items()}
    sigma2 = statistics.mean([float(np.var(v)) for v in per_unit.values() if len(v) > 1])
    pool = statistics.mean(means.values())
    mean_n = statistics.mean([len(v) for v in per_unit.values()])
    tau2 = max(statistics.pvariance(list(means.values())) - sigma2 / mean_n, 0.0)
    return tau2, sigma2, pool


def project(scores: np.ndarray, mix: dict[int, float], md: dict[int, float],
            rng: np.random.Generator, draws: int = DRAWS) -> tuple[float, float]:
    """(best-series score, running-total score) for one role.

    `scores` is the role's per-game score distribution, already averaged across the role's
    players *within* each game — the order the glossary specifies.
    """
    lens = sorted(mix)
    lp = np.array([mix[n] for n in lens], dtype=float)
    lp /= lp.sum()
    ms = sorted(md)
    mp = np.array([md[n] for n in ms], dtype=float)
    mp /= mp.sum()

    n_series = rng.choice(ms, size=draws, p=mp)
    wide = max(lens)
    best = np.zeros(draws)
    total = np.zeros(draws)
    for i in range(1, max(ms) + 1):
        ngames = rng.choice(lens, size=draws, p=lp)
        drawn = scores[rng.integers(0, len(scores), size=(draws, wide))].astype(float)
        # blank the games a shorter series never reached, then sum the two best
        drawn = np.where(np.arange(wide)[None, :] < ngames[:, None], drawn, -np.inf)
        drawn.sort(axis=1)
        s = drawn[:, -2:].sum(axis=1)
        live = n_series >= i
        best = np.where(live, np.maximum(best, s), best)
        total += np.where(live, s, 0.0)
    return float(best.mean()), float(total.mean())


def length_correct(arrs: dict[str, np.ndarray], durs: dict[str, np.ndarray],
                   reliability: float) -> tuple[dict[str, np.ndarray], float]:
    """Correct each team's game scores to a common length, keeping only the reliable share.

    Nearly every emblem on this banner accumulates with game time — creep score, madstones,
    smokes, lotuses, stuns — so a team that happened to draw long games looks far better
    than it is. Measured over the event: +153 points per extra minute on the core banner,
    +128 on support, +76 on mid (Deaths pulls the other way, which is why mid is least
    sensitive).

    And a team's apparent length edge is almost all noise. Within-team duration variance is
    146 min^2 against a between-team spread of 12.2, of which 10.7 is what a 10-17 game mean
    would show by chance — leaving a true between-team variance of 1.4, i.e. **12% signal**.
    Duration is also a property of *both* teams in a game, so it does not belong to one of
    them in the first place.

    Each game is shifted along the pooled slope to the pool's mean duration, then the
    reliable fraction of the team's own edge is added back. `reliability = 1.0` is a no-op.
    Returns the corrected arrays and the fitted slope.
    """
    X = np.concatenate([durs[t] for t in arrs])
    Y = np.concatenate([arrs[t] for t in arrs])
    slope = float(np.polyfit(X, Y, 1)[0])
    ref = float(X.mean())
    out = {}
    for t, a in arrs.items():
        d = durs[t]
        edge = float(d.mean()) - ref
        out[t] = a - slope * ((d - ref) - reliability * edge)
    return out, slope


def role_game_match_ids(by_pg, resolved, slot, team) -> list[int]:
    """Match ids the role scored in, ascending — the canonical order for this role.

    Anything aligned against the score array (per-game condition flags for the suffix
    pricing, for instance) must use this same order. Iterating a dict's insertion order
    instead is silently arbitrary, and misaligning a flag with its game does not raise —
    it just prices the wrong games.
    """
    accts = [resolved[(team, r)] for r in ROLES[slot] if (team, r) in resolved]
    if not accts:
        return []
    counts = collections.Counter()
    for a in accts:
        counts.update(by_pg.get((slot, a), {}).keys())
    return sorted(m for m, c in counts.items() if c == len(accts))


def role_game_scores(by_pg, resolved, slot, team, combine) -> np.ndarray | None:
    """The role's per-game scores: its players averaged *within* each game, by match id."""
    accts = [resolved[(team, r)] for r in ROLES[slot] if (team, r) in resolved]
    mids = role_game_match_ids(by_pg, resolved, slot, team)
    if not mids:
        return None
    vals = [combine([by_pg[(slot, a)][m] for a in accts]) for m in mids]
    return np.array(vals, dtype=float)


# ---------------------------------------------------------------- main


def main() -> None:
    cfg, env = load_config(), load_env()
    mef = cfg["main_event_fantasy"]
    pts, banner, sc = mef["points"], mef["banner"], mef["scoring"]
    unmeasurable = set(sc.get("unmeasurable", []))
    rule = sc["period_rule"]
    require(rule in ("best_series", "sum_over_matches"), f"unknown period_rule {rule}")
    console.rule(f"[bold]Main event fantasy — period rule: {rule}")

    sim_path = OUTPUT / "main_event_sim.json"
    require(sim_path.exists(), "output/main_event_sim.json missing — run src.main_event first")
    sim = json.loads(sim_path.read_text())
    id_of_team = {v["team"]: int(k) for k, v in sim["ratings"].items()}

    games = fetch_player_games(cfg, env)
    resolved, rosters, team_entity, np_name = resolve_rosters(cfg, env, games)
    acct_meta = {a: (t, r) for (t, r), a in resolved.items()}
    name_of = {}
    for team, players in rosters.items():
        for role, nick in players:
            a = resolved[(team, role)]
            name_of[a] = np_name.get(a) or nick

    duration_of = {r["match_id"]: r["duration"] / 60.0 for r in games}
    by_pg: dict[tuple[str, int], dict[int, float]] = collections.defaultdict(dict)
    by_result = {s: {"win": [], "loss": []} for s in ROLES}
    team_games = collections.defaultdict(lambda: [0, 0])
    contrib = {s: collections.defaultdict(list) for s in ROLES}
    for r in games:
        a = r["account_id"]
        if a not in acct_meta:
            continue
        team, role = acct_meta[a]
        vals = stat_values(r, pts)
        if role == 1:
            team_games[team][0 if r["won"] else 1] += 1
        for slot, roles in ROLES.items():
            if role not in roles:
                continue
            mult = {k: v for k, v in banner[slot].items() if isinstance(v, float)}
            total = sum(m * vals[k] for k, m in mult.items() if k not in unmeasurable)
            by_pg[(slot, a)][r["match_id"]] = total
            by_result[slot]["win" if r["won"] else "loss"].append(total)
            for k, m in mult.items():
                if k not in unmeasurable:
                    contrib[slot][k].append(m * vals[k])

    combine = np.mean if sc["players_combine"] == "average" else np.sum
    role_scores, slopes = {}, {}
    for slot in ROLES:
        arrs, durs = {}, {}
        for team in {t for t, _r in resolved}:
            arr = role_game_scores(by_pg, resolved, slot, team, combine)
            if arr is None:
                continue
            arrs[team] = arr
            durs[team] = np.array(
                [duration_of[m] for m in role_game_match_ids(by_pg, resolved, slot, team)],
                dtype=float)
        if sc.get("length_adjust"):
            arrs, slopes[slot] = length_correct(arrs, durs, sc["length_reliability"])
        for team, a in arrs.items():
            role_scores[(slot, team)] = a
    console.log(f"scored {len(games)} player-games into {len(role_scores)} "
                f"team-slot game distributions")

    g_temp = sim["glicko_temperature"]
    rat = {v["team"]: (v["glicko2"], v["glicko2_rd"]) for v in sim["ratings"].values()}
    w_me = {t: statistics.mean([temper(glicko_expected(*rat[t], *rat[o]), g_temp)
                                for o in rat if o != t]) for t in rat}

    rng = np.random.default_rng(cfg["simulation"]["random_seed"])
    results = {}
    for slot in ROLES:
        pool_units = {t: v for (s, t), v in role_scores.items() if s == slot}
        tau2, sigma2, pool = shrink_components(pool_units)
        rows = []
        for team, arr in pool_units.items():
            in_field = team in id_of_team
            w = tau2 / (tau2 + sigma2 / len(arr)) if (tau2 + sigma2) > 0 else 1.0
            raw = float(arr.mean())
            shrunk = w * raw + (1 - w) * pool
            won, lost = team_games[team]
            w_gs = won / (won + lost) if (won + lost) else 0.5
            adj = form_adjustment(statistics.mean(by_result[slot]["win"]),
                                  statistics.mean(by_result[slot]["loss"]),
                                  w_gs, w_me.get(team, w_gs)) if in_field else 1.0
            scaled = arr * ((shrunk / raw) if raw else 1.0) * adj

            if in_field:
                st = sim["headline"][str(id_of_team[team])]
                mix = {int(k): v for k, v in st["game_len_mix"].items()}
                md = {int(k): v for k, v in st["matches_dist"].items() if v > 0}
                best, total = project(scaled, mix, md, rng)
                exp_m = st["exp_matches"]
            else:
                best = total = exp_m = 0.0

            rows.append({
                "team": team, "in_field": in_field,
                "players": " + ".join(name_of[resolved[(team, r)]] for r in ROLES[slot]),
                "n_games": int(len(arr)), "raw_per_game": raw, "shrunk_per_game": shrunk,
                "shrink_w": w, "gs_win_rate": w_gs, "me_win_rate": w_me.get(team),
                "form_adj": adj, "exp_matches": exp_m,
                "best_series": best, "sum_over_matches": total,
                "projected": best if rule == "best_series" else total,
            })
        rows.sort(key=lambda x: -x["projected"])
        results[slot] = {
            "rows": rows, "tau2": tau2, "sigma2": sigma2, "pool": pool,
            "contrib": {k: statistics.mean(v) for k, v in contrib[slot].items()},
        }

    payload = {"generated_from": sim["generated"], "period_rule": rule,
               "players_combine": sc["players_combine"],
               "length_adjust": bool(sc.get("length_adjust")),
               "length_reliability": sc.get("length_reliability"),
               "length_slope_pts_per_min": slopes,
               "period_rule_source": sc["period_rule_source"],
               "results": results, "banner": {s: banner[s] for s in ROLES},
               "unmeasurable": sorted(unmeasurable)}
    (OUTPUT / "main_event_fantasy.json").write_text(json.dumps(payload, indent=2, default=float))

    for slot in ROLES:
        console.log(f"\n[bold]{slot.upper()}[/]")
        for i, r in enumerate([x for x in results[slot]["rows"] if x["in_field"]], 1):
            console.log(f"  {i}. {r['team']:<16}{r['players'][:26]:<27}"
                        f"best-series {r['best_series']:>9,.0f}   "
                        f"running-total {r['sum_over_matches']:>9,.0f}")
    console.log(f"\n[green]wrote[/] {OUTPUT/'main_event_fantasy.json'}")


if __name__ == "__main__":
    main()
