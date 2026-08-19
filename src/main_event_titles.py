"""Which title to wear, and how far the unmeasured quantities could move the picks.

Downstream of `src.main_event_fantasy`, and scored through the same confirmed rule: role
players averaged per game, two best games of a series summed, **best series of the period
only**. That last step is not a detail for titles either — it changes what a conditional
bonus is worth, and in opposite directions depending on the condition:

  - A bonus that lands **at random** (the Lucky) is worth *more* than its headline percent,
    because a boosted series is likelier to become the one that counts.
  - A bonus that lands on a player's **bad** games (the Underdog, which pays when they lose)
    is worth far *less*, because those games are dropped twice over — once by the two-best
    rule and again by the best-series rule.

So every suffix is bootstrapped through the real scoring pipeline rather than priced as
`bonus x P(condition)`. The trigger probabilities themselves are measured on the 109 games
that were just played, not assumed.

The prefix cannot be measured here at all: Valve's hero-colour tags live in the client's
`npc_heroes.txt` and are exposed by no public API, so it uses third-party per-player
frequencies weighted by each slot's share of projected points, and says so.

Run: python -m src.main_event_titles   (after src.main_event_fantasy)
"""
from __future__ import annotations

import collections
import json
import statistics

import numpy as np

from .common import (DATA, MANUAL, OUTPUT, console, load_config, load_env,
                     opendota_explorer, require)
from .ingest.groupstage import LEAGUE_ID
from .main_event_fantasy import (ROLES, fetch_player_games, length_correct,
                                 resolve_rosters, role_game_match_ids, role_game_scores,
                                 shrink_components, stat_values)

TIER_BONUS = {"I": 10, "II": 30, "III": 60, "IV": 100, "V": 150}
LUCKY_DIGIT_P = 0.10          # the last digit of a duration is uniform by construction

# The banner as emblem specs, in slot order, so an alternative composition rule can be
# recomputed from first principles rather than re-transcribed.
BANNER_SPEC = {
    "core":    [("creeps", "IV", "friendly"), ("teamfight", "I", "unique"),
                ("madstones", "IV", "unique"), ("stuns", "V", "friendly"),
                ("gpm", "V", "friendly")],
    "mid":     [("deaths", "V", "benevolent"), ("lotuses", "IV", "benevolent"),
                ("teamfight", "IV", "benevolent"), ("creeps", "IV", "friendly"),
                ("stuns", "II", "fractal")],
    "support": [("smokes", "V", "benevolent"), ("courier", "I", "benevolent"),
                ("lotuses", "V", "benevolent"), ("stuns", "III", "friendly"),
                ("watchers", "II", "vampiric")],
}


def emblem_multipliers(spec, multiplicative: bool) -> dict[str, float]:
    """Compose quality and trait bonuses under either reading."""
    n = len(spec)
    n_friendly = sum(1 for s in spec if s[2] == "friendly")
    n_unique = sum(1 for s in spec if s[2] == "unique")
    all_diff = len({s[1] for s in spec}) == n

    out = {}
    for i, (stat, tier, trait) in enumerate(spec):
        trait_add = 0
        if trait == "friendly" and n_friendly >= 3:
            trait_add += 50
        if trait == "unique" and n_unique == 1:
            trait_add += 30
        if trait == "fractal" and all_diff:
            trait_add += 60
        if trait == "vampiric":
            trait_add += 50
        for j in (i - 1, i + 1):
            if 0 <= j < n:
                if spec[j][2] == "benevolent":
                    trait_add += 20
                if spec[j][2] == "vampiric":
                    trait_add -= 10
        out[stat] = ((1 + TIER_BONUS[tier] / 100) * (1 + trait_add / 100) if multiplicative
                     else 1 + TIER_BONUS[tier] / 100 + trait_add / 100)
    return out


def fetch_match_context(cfg, env) -> dict[int, dict]:
    rows = opendota_explorer(
        f"SELECT match_id, duration, first_blood_time FROM matches WHERE leagueid={LEAGUE_ID}",
        cfg, env, label="ti2026_match_context")
    return {r["match_id"]: r for r in rows}


def fetch_special_deaths(cfg, env) -> dict:
    rows = opendota_explorer(f"""
        SELECT k AS killer, sum((pm.killed_by::jsonb->>k)::numeric) AS deaths
        FROM player_matches pm JOIN matches m ON m.match_id=pm.match_id
        CROSS JOIN LATERAL jsonb_object_keys(pm.killed_by::jsonb) AS k
        WHERE m.leagueid={LEAGUE_ID}
          AND (k = 'npc_dota_miniboss' OR k = 'dota_fountain')
        GROUP BY 1""", cfg, env, label="ti2026_special_deaths")
    return {r["killer"]: float(r["deaths"] or 0) for r in rows}


# ---------------------------------------------------------------- scoring engine


def period_score(scores, flags, mix, md, rng, bonus_pct=0.0, kind=None, draws=30000):
    """E[period score] under the confirmed pipeline, optionally with one suffix applied.

    `flags` is a per-game boolean array aligned with `scores` for sample-derived conditions
    (lost the game, game under 25 minutes). `kind` selects how the bonus attaches:
      None      - no bonus (baseline)
      'flag'    - to games where `flags` is true
      'random'  - to games independently at LUCKY_DIGIT_P
      'decider' - to the final game of a series, and only when the series went the distance
    Common random numbers throughout: every variant is scored on the same draws as the
    baseline, otherwise the sampling noise swamps effects this small.
    """
    lens = sorted(mix)
    lp = np.array([mix[n] for n in lens], float)
    lp /= lp.sum()
    ms = sorted(md)
    mp = np.array([md[n] for n in ms], float)
    mp /= mp.sum()
    wide = max(lens)

    st = rng.bit_generator.state                      # rewind so every call sees one stream
    n_series = rng.choice(ms, size=draws, p=mp)
    best = np.zeros(draws)
    for i in range(1, max(ms) + 1):
        ngames = rng.choice(lens, size=draws, p=lp)
        idx = rng.integers(0, len(scores), size=(draws, wide))
        vals = scores[idx].astype(float)
        coin = rng.random((draws, wide)) < LUCKY_DIGIT_P
        if kind == "flag":
            vals = vals * (1 + bonus_pct / 100 * flags[idx])
        elif kind == "random":
            vals = vals * (1 + bonus_pct / 100 * coin)
        elif kind == "decider":
            # "the last possible game of a series": game 3 of a Bo3, game 5 of a Bo5. A Bo5
            # that ends 3-0 or 3-1 never reaches its last possible game. Only the grand
            # final is a Bo5 and the game-length mix does not label it, so a 3-game Bo5
            # sweep is counted here as if it were a Bo3 decider — an overcount of roughly
            # one match in a hundred.
            is_last = (np.arange(wide)[None, :] == (ngames[:, None] - 1)) & \
                      ((ngames[:, None] == 3) | (ngames[:, None] == 5))
            vals = vals * (1 + bonus_pct / 100 * is_last)
        vals = np.where(np.arange(wide)[None, :] < ngames[:, None], vals, -np.inf)
        vals.sort(axis=1)
        s = vals[:, -2:].sum(axis=1)
        best = np.where(n_series >= i, np.maximum(best, s), best)
    rng.bit_generator.state = st
    return float(best.mean())


def main() -> None:
    cfg, env = load_config(), load_env()
    mef = cfg["main_event_fantasy"]
    pts, banner, sc = mef["points"], mef["banner"], mef["scoring"]
    unmeasurable = set(sc["unmeasurable"])
    console.rule("[bold]Main event fantasy — titles and sensitivities")

    ref = json.loads((MANUAL / "fantasy_reference.json").read_text())
    fan = json.loads((OUTPUT / "main_event_fantasy.json").read_text())
    sim = json.loads((OUTPUT / "main_event_sim.json").read_text())
    id_of_team = {v["team"]: int(k) for k, v in sim["ratings"].items()}

    # ---- the additive reading must reproduce the in-game banner exactly
    add = {s: emblem_multipliers(BANNER_SPEC[s], False) for s in ROLES}
    mul = {s: emblem_multipliers(BANNER_SPEC[s], True) for s in ROLES}
    for slot in ROLES:
        for stat, m in add[slot].items():
            want = banner[slot][stat]
            require(abs(m - want) < 1e-9,
                    f"additive rule gives {slot}/{stat}={m:.2f}, banner says {want:.2f}")
    console.log("[green]additive composition reproduces all 15 in-game emblem percentages[/]")

    games = fetch_player_games(cfg, env)
    resolved, rosters, team_entity, np_name = resolve_rosters(cfg, env, games)
    acct_meta = {a: (t, r) for (t, r), a in resolved.items()}

    ctx = fetch_match_context(cfg, env)
    special = fetch_special_deaths(cfg, env)

    def build(mult_by_slot, watchers=None):
        """Per-team role-game score arrays and aligned per-game flags."""
        by_pg = collections.defaultdict(dict)
        flags = collections.defaultdict(dict)
        for r in games:
            a = r["account_id"]
            if a not in acct_meta:
                continue
            _team, role = acct_meta[a]
            vals = stat_values(r, pts)
            for slot, roles in ROLES.items():
                if role not in roles:
                    continue
                by_pg[(slot, a)][r["match_id"]] = sum(
                    m * vals[k] for k, m in mult_by_slot[slot].items() if k not in unmeasurable)
                flags[(slot, a)][r["match_id"]] = (not r["won"],
                                                   ctx[r["match_id"]]["duration"] < 25 * 60)
        arrs, flg, raw = {}, {}, {}
        for slot in ROLES:
            for team in id_of_team:
                arr = role_game_scores(by_pg, resolved, slot, team, np.mean)
                if arr is None:
                    continue
                # the watcher overlay only exists on the support banner
                if watchers is not None and "watchers" in mult_by_slot[slot]:
                    arr = arr + mult_by_slot[slot]["watchers"] * watchers.get(team, 0.0) \
                        / len(ROLES[slot])
                raw[(slot, team)] = arr
                arrs[(slot, team)] = arr
                # flags MUST use the same canonical match order the score array was built in
                a0 = resolved[(team, ROLES[slot][0])]
                mids = role_game_match_ids(by_pg, resolved, slot, team)
                require(len(mids) == len(arr),
                        f"{slot}/{team}: {len(mids)} match ids vs {len(arr)} scores")
                flg[(slot, team)] = (np.array([flags[(slot, a0)][m][0] for m in mids]),
                                     np.array([flags[(slot, a0)][m][1] for m in mids]))
        if sc.get("length_adjust"):
            for slot in ROLES:
                sub = {t: v for (s_, t), v in arrs.items() if s_ == slot}
                dur = {t: np.array([ctx[m]["duration"] / 60.0
                                    for m in role_game_match_ids(by_pg, resolved, slot, t)])
                       for t in sub}
                fixed, _slope = length_correct(sub, dur, sc["length_reliability"])
                for t, v in fixed.items():
                    arrs[(slot, t)] = v
        return arrs, flg

    base_arrs, base_flags = build(add)
    adj = {s: {r["team"]: r["form_adj"] for r in fan["results"][s]["rows"]} for s in ROLES}
    rng = np.random.default_rng(cfg["simulation"]["random_seed"])

    def rank(arrs):
        out = {}
        for slot in ROLES:
            pool = {t: v for (s, t), v in arrs.items() if s == slot}
            tau2, sigma2, pm = shrink_components(pool)
            rows = []
            for team, a in pool.items():
                w = tau2 / (tau2 + sigma2 / len(a))
                scaled = a * ((w * a.mean() + (1 - w) * pm) / a.mean()) * adj[slot][team]
                st = sim["headline"][str(id_of_team[team])]
                mix = {int(k): v for k, v in st["game_len_mix"].items()}
                md = {int(k): v for k, v in st["matches_dist"].items() if v > 0}
                rows.append({"team": team,
                             "projected": period_score(scaled, None, mix, md, rng)})
            rows.sort(key=lambda r: -r["projected"])
            out[slot] = rows
        return out

    sens = {"headline": rank(base_arrs),
            "multiplicative_traits": rank(build(mul)[0]),
            "with_reference_watchers": rank(build(add, ref["watchers_per_game_pair"])[0])}

    # ---- suffixes, priced through the real pipeline on the leading pick of each slot
    picks = {s: fan["results"][s]["rows"][0]["team"] for s in ROLES}
    lead = picks["core"]
    a = base_arrs[("core", lead)]
    lost, short = base_flags[("core", lead)]
    st = sim["headline"][str(id_of_team[lead])]
    mix = {int(k): v for k, v in st["game_len_mix"].items()}
    md = {int(k): v for k, v in st["matches_dist"].items() if v > 0}
    bonus = {k: v["bonus"] for k, v in ref["suffixes"].items() if not k.startswith("_")}
    conds = {k: v["condition"] for k, v in ref["suffixes"].items() if not k.startswith("_")}

    base = period_score(a, None, mix, md, rng)
    boot = {
        "the Underdog": period_score(a, lost, mix, md, rng, bonus["the Underdog"], "flag") / base - 1,
        "the Decisive": period_score(a, short, mix, md, rng, bonus["the Decisive"], "flag") / base - 1,
        "the Lucky":    period_score(a, None, mix, md, rng, bonus["the Lucky"], "random") / base - 1,
        "the Clutch":   period_score(a, None, mix, md, rng, bonus["the Clutch"], "decider") / base - 1,
    }

    n_games = len(ctx)
    fb = [c["first_blood_time"] for c in ctx.values() if c["first_blood_time"] is not None]
    measured = {
        "the Patient": sum(1 for t in fb if t >= 600) / len(fb),
        "the Flayed Twins Acolyte": sum(1 for t in fb if t < 0) / len(fb),
        "the Tormented": special.get("npc_dota_miniboss", 0.0) / (n_games * 10),
        "the Cruel": special.get("dota_fountain", 0.0) / (n_games * 10),
    }
    suffix = []
    for name, b in bonus.items():
        if name in boot:
            ev, how = boot[name], "priced through the full scoring pipeline"
        else:
            ev = b / 100 * measured.get(name, 0.0)
            how = f"measured p={measured.get(name, 0.0):.3%} over {n_games} games"
        suffix.append({"suffix": name, "bonus_pct": b, "condition": conds[name],
                       "ev": ev, "basis": how})
    suffix.sort(key=lambda r: -r["ev"])

    # ---- prefixes, weighted by each slot's share of the projected total
    proj = {s: fan["results"][s]["rows"][0]["projected"] for s in ROLES}
    tot = sum(proj.values())
    share = {s: proj[s] / tot for s in ROLES}
    freq, order = ref["prefix_freq_by_player"], ref["_prefix_freq_order"]
    names = {s: [np_name.get(resolved[(picks[s], r)]) for r in ROLES[s]] for s in ROLES}
    missing = sorted({n for v in names.values() for n in v if n not in freq})
    prefix = []
    for i, p in enumerate(order):
        ev = sum(share[s] * statistics.mean([freq[n][i] / 100 for n in names[s] if n in freq])
                 * ref["prefix_bonus_pct"][p] / 100
                 for s in ROLES if any(n in freq for n in names[s]))
        prefix.append({"prefix": p, "bonus_pct": ref["prefix_bonus_pct"][p],
                       "condition": ref["prefix_condition"][p], "ev": ev})
    prefix.sort(key=lambda r: -r["ev"])
    if missing:
        console.log(f"  [yellow]no colour frequencies for: {missing}[/]")

    payload = {"lineup": {s: {"team": picks[s], "players": fan["results"][s]["rows"][0]["players"],
                              "projected": proj[s], "share": share[s]} for s in ROLES},
               "prefix": prefix, "suffix": suffix, "suffix_measured_rates": measured,
               "sensitivity": sens, "prefix_source": ref["_source"], "n_event_games": n_games}
    (OUTPUT / "main_event_titles.json").write_text(json.dumps(payload, indent=2, default=float))

    console.log("\n[bold]SUFFIX[/]")
    for r in suffix:
        console.log(f"   {r['ev']:+7.2%}  {r['suffix']:<26} +{r['bonus_pct']}%  {r['basis']}")
    console.log("\n[bold]PREFIX[/]  (slot weights: "
                + ", ".join(f"{s} {share[s]:.0%}" for s in share) + ")")
    for r in prefix:
        console.log(f"   {r['ev']:+7.2%}  {r['prefix']:<14} +{r['bonus_pct']}%  {r['condition']}")
    console.log("\n[bold]SENSITIVITY[/]")
    for label, res in sens.items():
        console.log(f"   {label:<26} " + " | ".join(
            f"{s}: {res[s][0]['team']}" for s in ROLES))
    console.log(f"\n[green]wrote[/] {OUTPUT/'main_event_titles.json'}")


if __name__ == "__main__":
    main()
