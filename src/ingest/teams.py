"""Resolve the 16 TI 2026 teams to OpenDota team_ids by roster overlap.

TI2026_MODEL.md §13: orgs rebrand and re-register, so the same roster can appear under
two team_ids and two names. Reconcile via roster overlap, not name string matching.

This window contains a textbook case: Tundra Esports' roster transferred to 1w Team on
2026-06-01, and that team is entered at TI as "Iron Wing". Matching on the org name would
either miss the team entirely or attach it to the wrong history.

Method:
  1. Read the 16 rosters (player nicknames) from the cached Liquipedia TI 2026 page.
  2. Map nicknames to account_ids via OpenDota's `notable_players`, normalising the
     decorations pros put in their tags.
  3. Score every *merged entity* from `src.transform.identity` by how much of its
     five-man core the roster covers.
  4. Highest core overlap wins, ties broken by recency then volume. Fewer than
     `MIN_ROSTER_OVERLAP` matched -> flagged, never silently guessed.

Scoring on core overlap rather than raw appearances is what makes this correct: the
HULIGANI five had made scattered appearances for L1GA TEAM, a 2,335-game entity that
shares exactly one player with them, and an appearance-count vote picks that over their
own roster. Run `src.transform.identity` before this module.

Run: python -m src.ingest.teams
"""
from __future__ import annotations

import json
import re
import urllib.parse
from collections import defaultdict

from ..common import (DATA, RAW, console, cached_get, load_config, load_env,
                      opendota_explorer, require)

TEAMS_FILE = DATA / "ti2026_teams.json"
MIN_ROSTER_OVERLAP = 3


def read_rosters(cfg) -> dict[str, list[str]]:
    """Team name -> player nicknames, from the TI 2026 participants section."""
    lp = cfg["liquipedia"]
    url = (f"{lp['base_url']}?action=parse&page="
           f"{urllib.parse.quote('The_International/2026')}&prop=wikitext&format=json")
    payload = json.loads(
        cached_get(url, user_agent=lp["user_agent"], subdir="liquipedia", timeout=60,
                   min_interval_s=lp["min_seconds_between_requests"]).body
    )
    wikitext = payload["parse"]["wikitext"]["*"]

    rosters: dict[str, list[str]] = {}
    blocks = re.split(r"\{\{Opponent\|", wikitext)[1:]
    for block in blocks:
        name = block.split("\n", 1)[0].strip()
        if not name:
            continue
        players = [
            m.group(1).strip()
            for m in re.finditer(r"\{\{Person\|role=([1-5])\|([^|}]+)", block)
            for m in [re.match(r"\{\{Person\|role=[1-5]\|([^|}]+)", m.group(0))]
            if m
        ]
        if players:
            rosters[name] = players
    return rosters


def _norm(name: str) -> str:
    """Fold the decorations pros put in their tags so names actually compare.

    Real cases in this window: `Kataomi`` vs `Kataomi`, `医者watson`` vs `watson`,
    `gpk~` vs `gpk`. Left unnormalised, four of the sixteen rosters look half-unresolved.
    """
    keep = [c for c in name.strip().lower() if c.isascii() and c.isalnum()]
    return "".join(keep)


def map_nicknames(rosters: dict[str, list[str]], cfg, env) -> dict[str, set[int]]:
    """Nickname -> candidate account_ids. Ambiguity is kept, not discarded.

    A nickname can map to several account_ids (recycled tags). Rather than dropping those,
    every candidate is returned and roster-core overlap disambiguates: a player counts as
    matched if any of its candidates sits in the entity's core.
    """
    rows = opendota_explorer(
        "SELECT account_id, name FROM notable_players WHERE name IS NOT NULL",
        cfg, env, label="notable_players",
    )
    exact: dict[str, set[int]] = defaultdict(set)
    normed: dict[str, set[int]] = defaultdict(set)
    for r in rows:
        acct = int(r["account_id"])
        exact[r["name"].strip().lower()].add(acct)
        normed[_norm(r["name"])].add(acct)

    out: dict[str, set[int]] = {}
    for players in rosters.values():
        for nick in players:
            hits = exact.get(nick.strip().lower()) or normed.get(_norm(nick))
            if not hits:
                # last resort: a normalised name that starts with the tag (Malady/Maladych)
                key = _norm(nick)
                if key:
                    pref = {a for n, accts in normed.items()
                            if n.startswith(key) and abs(len(n) - len(key)) <= 3
                            for a in accts}
                    hits = pref or None
            if hits:
                out[nick] = set(hits)
    return out


def resolve(rosters, nick_to_acct, entity_cores, team_names) -> list[dict]:
    """Match each TI roster to the merged entity whose CORE roster it overlaps most.

    Scoring on core overlap rather than "did this player ever appear here" matters: the
    HULIGANI five made scattered appearances for L1GA TEAM (2,335 games, a different
    squad sharing one player), which an appearance-count vote picks over their own
    100-game entity. Core overlap picks the right one.
    """
    resolved = []
    for team, players in rosters.items():
        known = {p: a for p in players if (a := nick_to_acct.get(p))}

        def overlap_with(core: set[int]) -> list[str]:
            return sorted(p for p, accts in known.items() if accts & core)

        scored = []
        for canon, info in entity_cores.items():
            hit = overlap_with(set(info["core"]))
            if hit:
                scored.append((len(hit), info["last_month"], info["games"], int(canon)))
        scored.sort(reverse=True)

        best = scored[0] if scored else None
        overlap = best[0] if best else 0
        best_id = best[3] if best else None

        flags = []
        if len(known) < len(players):
            flags.append(f"unmapped_players={len(players) - len(known)}")
        if overlap < MIN_ROSTER_OVERLAP:
            flags.append("low_roster_overlap")
        if best_id is None:
            flags.append("unresolved")

        matched = overlap_with(set(entity_cores[str(best_id)]["core"])) if best_id else []

        resolved.append({
            "liquipedia_name": team,
            "team_id": best_id,
            "opendota_name": team_names.get(best_id),
            "roster_overlap": overlap,
            "roster_size": len(players),
            "mapped_accounts": len(known),
            "players": players,
            "matched_players": matched,
            "games_in_window": entity_cores[str(best_id)]["games"] if best_id else 0,
            "last_month": entity_cores[str(best_id)]["last_month"] if best_id else None,
            "runner_up": (
                {"team_id": scored[1][3], "name": team_names.get(scored[1][3]),
                 "overlap": scored[1][0]} if len(scored) > 1 else None
            ),
            "flags": flags,
        })
    return resolved


def main() -> None:
    cfg, env = load_config(), load_env()
    console.rule("[bold]Resolve TI 2026 teams to OpenDota team_ids")

    rosters = read_rosters(cfg)
    require(
        len(rosters) == cfg["swiss"]["n_teams"],
        f"parsed {len(rosters)} rosters from Liquipedia, expected {cfg['swiss']['n_teams']}",
    )
    console.log(f"parsed {len(rosters)} rosters")

    nick_to_acct = map_nicknames(rosters, cfg, env)
    console.log(f"mapped {len(nick_to_acct)} of "
                f"{sum(len(v) for v in rosters.values())} nicknames to account_ids")

    cores_file = DATA / "entity_cores.json"
    require(
        cores_file.exists(),
        f"{cores_file} missing — run `python -m src.transform.identity` first "
        "(team identity must be reconciled before TI teams can be resolved)",
    )
    entity_cores = json.loads(cores_file.read_text())

    # Fetched wholesale rather than with an IN list: 2,521 ids in the URL trips HTTP 431.
    cand = {int(c) for c in entity_cores}
    names = {
        int(r["team_id"]): r["name"]
        for r in opendota_explorer(
            "SELECT team_id, name FROM teams WHERE name IS NOT NULL",
            cfg, env, label="team_names_all")
        if int(r["team_id"]) in cand
    }

    resolved = resolve(rosters, nick_to_acct, entity_cores, names)

    # Real team-level game counts from the post-merge games table. The entity_cores figure
    # sums per-player appearances (~5x a team's games) and would flatter every team.
    import duckdb
    from ..common import DB_PATH

    con = duckdb.connect(str(DB_PATH), read_only=True)
    min_games = cfg["data"]["min_games_per_team"]
    for t in resolved:
        tid = t["team_id"]
        n, last = con.execute(
            "SELECT count(*), max(start_time)::VARCHAR FROM games "
            "WHERE team_a_id = ? OR team_b_id = ?", [tid, tid]).fetchone()
        t["games_in_window"] = int(n)
        t["last_game"] = (last or "")[:10]
        if n < min_games:
            t["flags"].append("low_confidence_few_games")
    con.close()

    # The 16 must map to 16 distinct entities.
    seen: dict[int, str] = {}
    for t in resolved:
        tid = t["team_id"]
        require(
            tid not in seen,
            f"two TI teams resolved to one entity: {seen.get(tid)} and "
            f"{t['liquipedia_name']} both -> {tid}",
        )
        seen[tid] = t["liquipedia_name"]

    TEAMS_FILE.write_text(json.dumps(resolved, indent=2))

    console.log("")
    for t in sorted(resolved, key=lambda x: -x["games_in_window"]):
        mark = "[red]!![/]" if t["flags"] else "  "
        console.log(
            f"{mark} {t['liquipedia_name'][:19]:<19} -> {str(t['team_id']):>9} "
            f"{str(t['opendota_name'])[:18]:<18} roster {t['roster_overlap']}/{t['roster_size']} "
            f"games {t['games_in_window']:>4} last {t['last_game']} {' '.join(t['flags'])}"
        )

    unresolved = [t for t in resolved if t["team_id"] is None]
    require(not unresolved, f"unresolved teams: {[t['liquipedia_name'] for t in unresolved]}")
    console.log(f"\n[green]wrote[/] {TEAMS_FILE}")


if __name__ == "__main__":
    main()
