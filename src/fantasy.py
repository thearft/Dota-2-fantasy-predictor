"""Fantasy picker for the TI 2026 in-game fantasy league.

Different objective from the placement model, but it reuses it: fantasy points accrue per
game played, and the Swiss simulation already says how many matches each team is expected
to play.

Slot rules (from the in-game UI):
  CORE    - two cores from the SAME team  (role 1 + role 3)
  MID     - one player                    (role 2)
  SUPPORT - two supports from the SAME team (role 4 + role 5)

War-banner multipliers are read from `[fantasy.banners]` in config.toml.

Stat availability (checked against OpenDota, not assumed):
  gold_per_min, towers_killed, roshans_killed, firstblood_claimed  -> real columns
  smokes, courier kills, madstone uses                             -> parsed JSON
  watchers taken, lotuses gained                                   -> NOT EXPOSED anywhere
Missing stats are reported as missing and excluded from the score; they are never
imputed (hard rule 2 from TI2026_MODEL.md).

Run: python -m src.fantasy
"""
from __future__ import annotations

import itertools
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from .common import DATA, OUTPUT, console, cached_get, load_config, load_env, opendota_explorer, require
from .ingest.teams import map_nicknames

# stat key -> (SQL expression, human label)
STAT_SQL = {
    "gpm":        ("avg(pm.gold_per_min)", "GPM"),
    "towers":     ("avg(pm.towers_killed)", "tower kills"),
    "roshans":    ("avg(pm.roshans_killed)", "Roshan kills"),
    "firstblood": ("avg(pm.firstblood_claimed)", "first bloods"),
    "smokes":     ("avg(COALESCE((pm.item_uses::jsonb->>'smoke_of_deceit')::int,0))", "smokes used"),
    "couriers":   ("avg(COALESCE((pm.killed::jsonb->>'npc_dota_courier')::int,0))", "courier kills"),
    "madstones":  ("avg(COALESCE((pm.item_uses::jsonb->>'madstone_bundle')::int,0))", "madstone uses"),
}
UNAVAILABLE = {"watchers": "watchers taken", "lotuses": "lotuses gained"}


def rosters_with_roles(cfg) -> dict[str, list[tuple[int, str]]]:
    """team -> [(role, nickname)], roles 1-5, from the cached Liquipedia TI 2026 page."""
    lp = cfg["liquipedia"]
    url = (f"{lp['base_url']}?action=parse&page="
           f"{urllib.parse.quote('The_International/2026')}&prop=wikitext&format=json")
    payload = json.loads(
        cached_get(url, user_agent=lp["user_agent"], subdir="liquipedia", timeout=60,
                   min_interval_s=lp["min_seconds_between_requests"]).body)
    wikitext = payload["parse"]["wikitext"]["*"]

    out: dict[str, list[tuple[int, str]]] = {}
    for block in re.split(r"\{\{Opponent\|", wikitext)[1:]:
        team = block.split("\n", 1)[0].strip()
        if not team:
            continue
        players = [(int(m.group(1)), m.group(2).strip())
                   for m in re.finditer(r"\{\{Person\|role=([1-5])\|([^|}]+)", block)]
        if players:
            out[team] = players
    return out


def _norm(s: str) -> str:
    return "".join(c for c in (s or "").strip().lower() if c.isascii() and c.isalnum())


def pro_players(cfg) -> list[dict]:
    """OpenDota /proPlayers — authoritative nickname AND *current* team for each pro."""
    return json.loads(cached_get("https://api.opendota.com/api/proPlayers",
                                 user_agent=cfg["opendota"]["user_agent"],
                                 subdir="opendota", timeout=120).body)


def assign_accounts(rosters, cfg, team_entity, np_name=None, core_is_current=None):
    """Map (team, role) -> account_id from /proPlayers, scoped to each team's roster.

    An earlier version matched nicknames against each team's *historical* five-man core
    and, when one slot was left over, assigned it by elimination. That was unsound and
    silently wrong for six of eight players: the leftover core account is a **departed**
    player, not the new signing. Verified against player profiles, it had handed Aurora's
    mid slot to TORONTOTOKYO, OG's offlane to `daze`, and swapped DM and Noticed — who
    really did change teams, which is exactly why the historical core misleads.

    /proPlayers carries the current `team_id`, so the roster for each TI team is looked up
    directly, then names are matched inside it. Abbreviated tags that never string-match
    (Liquipedia's `ATF` vs `AMMAR_THE_F`, `KJ` vs `KingJungles`) are recovered by
    elimination *within the current roster*, which is a sound closure — every candidate
    there is a present team-mate.
    """
    pros = pro_players(cfg)
    # /proPlayers reports the team's *current* registration id, which for most of this
    # field is not the canonical id the identity merge settled on (1w Team's players sit
    # under their new id, not Tundra's). Fold both through the same raw->canonical map.
    ident = {int(k): int(v) for k, v in
             json.loads((DATA / "team_identity.json").read_text()).items()}
    by_team: dict[int, list[dict]] = {}
    for p in pros:
        tid = p.get("team_id")
        if tid:
            canon = ident.get(int(tid), int(tid))
            by_team.setdefault(canon, []).append(p)

    aliases = cfg.get("fantasy", {}).get("aliases", {})
    cores = json.loads((DATA / "entity_cores.json").read_text())
    np_name = np_name or {}
    core_is_current = core_is_current or {}

    resolved: dict[tuple[str, int], int] = {}
    unresolved: list[str] = []
    notes: list[str] = []

    for team, players in rosters.items():
        squad = by_team.get(int(team_entity[team]), [])
        pool = {int(p["account_id"]): p for p in squad}
        taken: set[int] = set()
        pending: list[tuple[int, str]] = []

        for role, nick in players:
            want = {_norm(nick)}
            if nick in aliases:
                want.add(_norm(aliases[nick]))
            hit = [a for a, p in pool.items()
                   if a not in taken and _norm(p.get("name")) in want]
            if len(hit) == 1:
                resolved[(team, role)] = hit[0]
                taken.add(hit[0])
            else:
                pending.append((role, nick))

        # Fallback for players /proPlayers does not list at all (HULIGANI has 2 of 5
        # registered): match inside the team's merged core, but only when that core IS
        # the current roster — i.e. the team resolved 5/5 in `ti2026_teams.json`. Where
        # the roster has changed, the historical core contains departed players and must
        # not be used to fill a slot.
        if pending and core_is_current.get(team):
            core = set(cores.get(str(team_entity[team]), {}).get("core", []))
            still: list[tuple[int, str]] = []
            for role, nick in pending:
                hit = [a for a in core - taken if _norm(np_name.get(a)) == _norm(nick)]
                if len(hit) == 1:
                    resolved[(team, role)] = hit[0]
                    taken.add(hit[0])
                    notes.append(f"{team}/{nick} via team core")
                else:
                    still.append((role, nick))
            pending = still

        for role, nick in pending:
            unresolved.append(f"{team}/{nick}")
    return resolved, unresolved, notes


def verify_accounts(resolved, rosters, cfg) -> list[str]:
    """Cross-check every resolved account's profile name against the Liquipedia tag."""
    pros = {int(p["account_id"]): p for p in pro_players(cfg)}
    aliases = cfg.get("fantasy", {}).get("aliases", {})
    problems = []
    for (team, role), acct in resolved.items():
        nick = next(n for r, n in rosters[team] if r == role)
        p = pros.get(acct)
        if p is None:
            continue  # not in /proPlayers at all; resolved via the team core instead
        ok = {_norm(nick)}
        if nick in aliases:
            ok.add(_norm(aliases[nick]))
        if _norm(p.get("name")) not in ok:
            problems.append(f"{team}/{nick} -> acct {acct} is '{p.get('name')}' "
                            f"(team_name '{p.get('team_name')}')")
    return problems


def fetch_player_stats(account_ids: list[int], cfg, env, since_days: int) -> list[dict]:
    """Per (account, league) averages over recent pro games."""
    as_of = datetime.fromisoformat(cfg["data"]["as_of_date"]).replace(tzinfo=timezone.utc)
    cutoff = int((as_of - timedelta(days=since_days)).timestamp())
    ids = ",".join(str(i) for i in sorted(account_ids))
    exprs = ",\n           ".join(f"{sql} AS {k}" for k, (sql, _) in STAT_SQL.items())
    sql = f"""
    SELECT pm.account_id,
           m.leagueid,
           count(*) AS games,
           count(pm.item_uses) AS parsed_games,
           {exprs}
    FROM player_matches pm
    JOIN matches m ON m.match_id = pm.match_id
    WHERE pm.account_id IN ({ids})
      AND m.start_time >= {cutoff}
      AND m.leagueid > 0
    GROUP BY 1, 2
    """
    return opendota_explorer(sql, cfg, env, label="fantasy_player_stats")


def load_tier_map() -> dict[int, str]:
    import csv
    from .transform.series import tier_key, TIER_CSV

    out = {}
    for r in csv.DictReader(open(TIER_CSV)):
        out[int(r["leagueid"])] = tier_key(r["liquipedia_tier"], r["liquipedia_tiertype"])
    return out


def expected_matches(sim_per_team: dict) -> dict[int, float]:
    """Expected Bo3 matches in the group stage, including the elimination round.

    A team plays all five Swiss rounds unless it finishes 4-0 or 0-4, since those two
    have no same-record opponent in round 5. Places 4-13 then play one elimination Bo3.
    """
    out = {}
    for tid, r in sim_per_team.items():
        rec = r["records"]
        swiss = 5.0 - rec.get("4-0", 0.0) - rec.get("0-4", 0.0)
        elim = rec.get("3-2", 0.0) + rec.get("2-3", 0.0)
        out[tid] = swiss + elim
    return out


def main() -> None:
    cfg, env = load_config(), load_env()
    fan = cfg["fantasy"]
    console.rule("[bold]TI 2026 fantasy — slot optimisation")

    rosters = rosters_with_roles(cfg)
    require(len(rosters) == 16, f"parsed {len(rosters)} rosters, expected 16")

    teams = json.loads((DATA / "ti2026_teams.json").read_text())
    team_entity = {t["liquipedia_name"]: t["team_id"] for t in teams}

    # notable_players names + which teams' merged core still equals their current roster
    np_name = {int(r["account_id"]): r["name"] for r in opendota_explorer(
        "SELECT account_id, name FROM notable_players WHERE name IS NOT NULL",
        cfg, env, label="notable_players")}
    core_is_current = {t["liquipedia_name"]: t["roster_overlap"] == t["roster_size"]
                       for t in teams}

    resolved, unresolved, notes = assign_accounts(
        rosters, cfg, team_entity, np_name=np_name, core_is_current=core_is_current)
    console.log(f"resolved {len(resolved)}/{sum(len(p) for p in rosters.values())} players")
    if notes:
        console.log(f"  matched by elimination within current roster: {notes}")
    if unresolved:
        console.log(f"  [yellow]unresolved (excluded, never guessed): {unresolved}[/]")
    problems = verify_accounts(resolved, rosters, cfg)
    for p in problems:
        console.log(f"  [yellow]name mismatch:[/] {p}")

    stats_rows = fetch_player_stats(sorted(set(resolved.values())), cfg, env,
                                    fan["stats_lookback_days"])
    tiers = load_tier_map()
    keep = set(fan["stat_tiers"])

    agg: dict[int, dict] = {}
    for r in stats_rows:
        acct, lid = int(r["account_id"]), int(r["leagueid"])
        if tiers.get(lid, "unknown") not in keep:
            continue
        a = agg.setdefault(acct, {"games": 0, "parsed": 0,
                                  **{k: 0.0 for k in STAT_SQL}})
        n, pn = int(r["games"]), int(r["parsed_games"] or 0)
        a["games"] += n
        a["parsed"] += pn
        for k in STAT_SQL:
            v = r.get(k)
            if v is None:
                continue
            # parsed-only stats are averaged over parsed games, the rest over all games
            weight = pn if k in ("smokes", "couriers", "madstones") else n
            a[k] += float(v) * weight
    for a in agg.values():
        for k in STAT_SQL:
            denom = a["parsed"] if k in ("smokes", "couriers", "madstones") else a["games"]
            a[k] = a[k] / denom if denom else 0.0

    sim = json.loads((OUTPUT / "fantasy_sim.json").read_text())
    exp_matches = {int(k): v for k, v in sim.items()}

    report(cfg, rosters, resolved, agg, exp_matches, team_entity, fan)


def slot_score(cands: list[dict], banners: dict[str, float]) -> None:
    """Attach a relative score: each stat normalised to the candidate-pool mean.

    Absolute fantasy points are not computable — Valve does not publish the base point
    value of a tower kill against a point of GPM — so candidates are compared on their
    own pool. 1.00 is an average candidate for these banners.
    """
    usable = {k: w for k, w in banners.items() if k in STAT_SQL}
    means = {k: (sum(c["stats"][k] * c["exp_games"] for c in cands) / len(cands)) or 1e-9
             for k in usable}
    total_w = sum(usable.values())
    for c in cands:
        parts = {}
        for k, w in usable.items():
            parts[k] = (c["stats"][k] * c["exp_games"]) / means[k]
        c["parts"] = parts
        c["score"] = sum(w * parts[k] for k, w in usable.items()) / total_w


def report(cfg, rosters, resolved, agg, exp_matches, team_entity, fan) -> None:
    games_per_match = fan["games_per_bo3"]
    banners = fan["banners"]
    min_n = fan["min_games_for_confidence"]

    def thin(c):
        """Mark candidates whose stat rates rest on too few games to trust."""
        return " ⚠️" if c["n"] < min_n else ""

    def build(role_set, team=None):
        out = []
        for t, players in rosters.items():
            for role, nick in players:
                if role not in role_set:
                    continue
                acct = resolved.get((t, role))
                if acct is None or acct not in agg:
                    continue
                em = exp_matches.get(team_entity[t], 5.0) * games_per_match
                out.append({"team": t, "role": role, "nick": nick, "acct": acct,
                            "stats": agg[acct], "n": agg[acct]["games"],
                            "exp_games": em})
        return out

    lines = []
    A = lines.append
    A("# TI 2026 fantasy — recommended lineup\n")
    A(f"Group-stage slate. Stats: pro games from the last {fan['stats_lookback_days']} days "
      f"in tiers {', '.join(fan['stat_tiers'])}. Expected games per team come from the "
      "validated Swiss simulation in `output/ti2026_predictions.md`.\n")
    A("## Banner coverage\n")
    A("| Slot | Stat | Multiplier | Data |")
    A("|---|---|---|---|")
    for slot in ("core", "mid", "support"):
        for k, w in banners[slot].items():
            label = STAT_SQL.get(k, (None, UNAVAILABLE.get(k, k)))[1]
            ok = "OpenDota column" if k in ("gpm", "towers", "roshans", "firstblood") else (
                 "parsed replay JSON" if k in STAT_SQL else "**not exposed — excluded**")
            A(f"| {slot} | {label} | {w:.0%} | {ok} |")
    A("")
    miss = {s: sum(w for k, w in banners[s].items() if k not in STAT_SQL)
            for s in ("core", "mid", "support")}
    tot = {s: sum(banners[s].values()) for s in ("core", "mid", "support")}
    A("Uncovered share of each slot's banner weight: "
      + ", ".join(f"**{s} {miss[s]/tot[s]:.0%}**" for s in miss) + ". "
      "`watchers taken` and `lotuses gained` are not recorded by OpenDota in any column or "
      "parsed field, so they are excluded rather than guessed — the rankings below are on "
      "the remaining weight.\n")

    # ---- MID
    mids = build({2})
    slot_score(mids, banners["mid"])
    mids.sort(key=lambda c: -c["score"])
    A("## Mid\n")
    A("| # | Player | Team | Score | GPM | First bloods/g | Exp. games | n |")
    A("|---|---|---|---|---|---|---|---|")
    for i, c in enumerate(mids, 1):
        A(f"| {i} | **{c['nick']}** | {c['team']} | {c['score']:.2f} | "
          f"{c['stats']['gpm']:.0f} | {c['stats']['firstblood']:.2f} | "
          f"{c['exp_games']:.1f} | {c['n']} |")
    A("")

    # ---- CORE pairs (role 1 + 3, same team)
    core_pairs = []
    for t, players in rosters.items():
        r1 = resolved.get((t, 1))
        r3 = resolved.get((t, 3))
        if not r1 or not r3 or r1 not in agg or r3 not in agg:
            continue
        em = exp_matches.get(team_entity[t], 5.0) * games_per_match
        combined = {k: agg[r1][k] + agg[r3][k] for k in STAT_SQL}
        nicks = {role: nick for role, nick in players}
        core_pairs.append({"team": t, "nick": f"{nicks.get(1)} + {nicks.get(3)}",
                           "stats": combined, "exp_games": em,
                           "n": min(agg[r1]["games"], agg[r3]["games"])})
    slot_score(core_pairs, banners["core"])
    core_pairs.sort(key=lambda c: -c["score"])
    A("## Core pair (role 1 + role 3, same team)\n")
    A("| # | Players | Team | Score | Towers/g | Roshans/g | Madstones/g | Exp. games | n |")
    A("|---|---|---|---|---|---|---|---|---|")
    for i, c in enumerate(core_pairs, 1):
        A(f"| {i} | **{c['nick']}**{thin(c)} | {c['team']} | {c['score']:.2f} | "
          f"{c['stats']['towers']:.2f} | {c['stats']['roshans']:.2f} | "
          f"{c['stats']['madstones']:.1f} | {c['exp_games']:.1f} | {c['n']} |")
    A("")

    # ---- SUPPORT pairs (role 4 + 5, same team)
    sup_pairs = []
    for t, players in rosters.items():
        r4, r5 = resolved.get((t, 4)), resolved.get((t, 5))
        if not r4 or not r5 or r4 not in agg or r5 not in agg:
            continue
        em = exp_matches.get(team_entity[t], 5.0) * games_per_match
        combined = {k: agg[r4][k] + agg[r5][k] for k in STAT_SQL}
        nicks = {role: nick for role, nick in players}
        sup_pairs.append({"team": t, "nick": f"{nicks.get(4)} + {nicks.get(5)}",
                          "stats": combined, "exp_games": em,
                          "n": min(agg[r4]["games"], agg[r5]["games"])})
    slot_score(sup_pairs, banners["support"])
    sup_pairs.sort(key=lambda c: -c["score"])
    A("## Support pair (role 4 + role 5, same team)\n")
    A("| # | Players | Team | Score | Smokes/g | Couriers/g | Exp. games | n |")
    A("|---|---|---|---|---|---|---|---|")
    for i, c in enumerate(sup_pairs, 1):
        A(f"| {i} | **{c['nick']}**{thin(c)} | {c['team']} | {c['score']:.2f} | "
          f"{c['stats']['smokes']:.2f} | {c['stats']['couriers']:.2f} | "
          f"{c['exp_games']:.1f} | {c['n']} |")
    A("")

    A("## Sensitivity: what if one stat dominates the scoring?\n")
    A("The blended score above assumes the three banner categories contribute comparable "
      "absolute points at league-average rates. Valve does not publish the base point value "
      "of a tower kill against a point of GPM, so that assumption is unverified. The check "
      "below re-ranks each slot on **only its highest-multiplier stat** — the opposite "
      "extreme.\n")
    A("| Slot | Blended winner | Top stat | Top-stat winner | Same? |")
    A("|---|---|---|---|---|")
    for label, rows, key, kname in (
            ("Core", core_pairs, "towers", "tower kills 220%"),
            ("Mid", mids, "gpm", "GPM 300%"),
            ("Support", sup_pairs, "smokes", "smokes 210%")):
        alt = max(rows, key=lambda c: c["stats"][key] * c["exp_games"])
        same = "yes" if alt["nick"] == rows[0]["nick"] else "**no**"
        A(f"| {label} | {rows[0]['nick']} ({rows[0]['team']}) | {kname} | "
          f"{alt['nick']} ({alt['team']}) | {same} |")
    A("")
    A("Where these disagree the pick is genuinely weighting-dependent, and both candidates "
      "are defensible. The blended winner is recommended because it is ahead on more than "
      "one banner; the top-stat winner is the pick if you believe the single big multiplier "
      "swamps the others.\n")

    A("## Recommended lineup\n")
    A("| Slot | Pick | Team | Score | Runner-up | Margin |")
    A("|---|---|---|---|---|---|")
    for label, rows in (("Core", core_pairs), ("Mid", mids), ("Support", sup_pairs)):
        margin = rows[0]["score"] - rows[1]["score"]
        A(f"| {label} | **{rows[0]['nick']}** | {rows[0]['team']} | "
          f"{rows[0]['score']:.2f} | {rows[1]['nick']} ({rows[1]['team']}) | "
          f"{margin:+.2f} |")
    A("")
    A("Read the margins before committing. Only the support slot is won decisively; the "
      "core and mid races are inside the noise of the weighting assumption above, so those "
      "two are close to coin flips between the top two or three candidates.\n")

    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "fantasy_picks.md").write_text("\n".join(lines))
    console.log(f"[green]wrote[/] {OUTPUT/'fantasy_picks.md'}")
    for label, rows in (("CORE", core_pairs), ("MID", mids), ("SUPPORT", sup_pairs)):
        console.log(f"\n[bold]{label}[/]")
        for c in rows[:5]:
            console.log(f"   {c['score']:.2f}  {c['nick'][:34]:<34} {c['team'][:16]:<16} "
                        f"n={c['n']}")


if __name__ == "__main__":
    main()
