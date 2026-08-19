"""Ingest the TI 2026 group stage itself — results, standings, and the playoff field.

The group-stage report was written from a rating snapshot frozen on 2026-08-04. Everything
downstream of the main event needs the opposite: what actually happened. This module pulls
the event's own game log and reconstructs it into series, Swiss rounds and final standings.

Two things are asserted rather than assumed, because both would silently corrupt the main
event if they were wrong:

  - **Swiss shape.** docs/PHASE0.md predicted rounds of 8/8/8/8/7 plus a 5-match
    elimination round, derived from the round-5 header having only seven matches. The
    reconstruction re-derives the round structure from the results and checks it.
  - **Round pairing.** Every Swiss match must pair two teams on identical records. If any
    round pairs unequal records, the reading of the format was wrong.

Run: python -m src.ingest.groupstage
"""
from __future__ import annotations

import collections
import json

from ..common import DATA, console, load_config, load_env, opendota_explorer, require

LEAGUE_ID = 19719          # TI 2026, confirmed in docs/PHASE0.md
EXPECTED_ROUNDS = [8, 8, 8, 8, 7]
EXPECTED_ELIM_MATCHES = 5


def fetch_games(cfg, env) -> list[dict]:
    sql = f"""
    SELECT m.match_id, m.start_time, m.series_id,
           m.radiant_team_id, m.dire_team_id, m.radiant_win, m.duration,
           rt.name AS radiant_name, dt.name AS dire_name
    FROM matches m
    LEFT JOIN teams rt ON rt.team_id = m.radiant_team_id
    LEFT JOIN teams dt ON dt.team_id = m.dire_team_id
    WHERE m.leagueid = {LEAGUE_ID}
    ORDER BY m.start_time
    """
    return opendota_explorer(sql, cfg, env, label="ti2026_groupstage_games")


def build_series(games: list[dict]) -> list[dict]:
    """Valve's own `series_id` groups the games; no time-gap clustering needed here."""
    by_series = collections.defaultdict(list)
    for g in games:
        require(g["series_id"] is not None,
                f"match {g['match_id']} has no series_id — cannot reconstruct the bracket")
        by_series[g["series_id"]].append(g)

    out = []
    for sid, rows in by_series.items():
        rows.sort(key=lambda r: r["start_time"])
        sides = {r["radiant_team_id"] for r in rows} | {r["dire_team_id"] for r in rows}
        require(len(sides) == 2, f"series {sid} involves {len(sides)} teams, expected 2")
        a, b = sorted(sides)
        tally = collections.Counter()
        for r in rows:
            tally[r["radiant_team_id"] if r["radiant_win"] else r["dire_team_id"]] += 1
        require(tally[a] != tally[b], f"series {sid} ended level at {tally[a]}-{tally[b]}")
        out.append({
            "series_id": sid, "start_time": rows[0]["start_time"], "n_games": len(rows),
            "team_a": a, "team_b": b, "score_a": tally[a], "score_b": tally[b],
            "winner": a if tally[a] > tally[b] else b,
            "match_ids": [r["match_id"] for r in rows],
        })
    out.sort(key=lambda s: s["start_time"])
    return out


def assign_rounds(series: list[dict]) -> tuple[dict[int, list[dict]], dict[int, list[int]]]:
    """Walk the event in time order; a team's round number is how many series it has played."""
    played = collections.Counter()
    record = collections.defaultdict(lambda: [0, 0])
    rounds = collections.defaultdict(list)
    for s in series:
        a, b = s["team_a"], s["team_b"]
        require(played[a] == played[b],
                f"series {s['series_id']} pairs teams on different round numbers "
                f"({played[a]} vs {played[b]}) — the Swiss reading is wrong")
        rnd = played[a] + 1
        s["round"] = rnd
        s["record_a"] = tuple(record[a])
        s["record_b"] = tuple(record[b])
        if rnd <= len(EXPECTED_ROUNDS):
            require(tuple(record[a]) == tuple(record[b]),
                    f"round {rnd} pairs {record[a]} against {record[b]} — Swiss pairing "
                    "is supposed to be strictly within score groups")
        rounds[rnd].append(s)
        w, l = (a, b) if s["winner"] == a else (b, a)
        record[w][0] += 1
        record[l][1] += 1
        played[a] += 1
        played[b] += 1
    return dict(rounds), {t: list(r) for t, r in record.items()}


def main() -> None:
    cfg, env = load_config(), load_env()
    console.rule("[bold]Ingest — TI 2026 group stage results")

    games = fetch_games(cfg, env)
    names = {}
    for g in games:
        names[g["radiant_team_id"]] = g["radiant_name"]
        names[g["dire_team_id"]] = g["dire_name"]
    require(len(names) == 16, f"expected 16 teams at the event, found {len(names)}")

    series = build_series(games)
    rounds, record = assign_rounds(series)

    shape = [len(rounds[r]) for r in sorted(rounds)]
    console.log(f"{len(games)} games -> {len(series)} series, round shape {shape}")
    require(shape[:5] == EXPECTED_ROUNDS,
            f"Swiss round shape {shape[:5]} does not match the format docs/PHASE0.md "
            f"derived ({EXPECTED_ROUNDS}) — re-read the format before trusting anything")
    require(len(shape) == 6 and shape[5] == EXPECTED_ELIM_MATCHES,
            f"expected a {EXPECTED_ELIM_MATCHES}-match elimination round, got {shape[5:]}")

    swiss_record = collections.defaultdict(lambda: [0, 0])
    for r in range(1, 6):
        for s in rounds[r]:
            w, l = ((s["team_a"], s["team_b"]) if s["winner"] == s["team_a"]
                    else (s["team_b"], s["team_a"]))
            swiss_record[w][0] += 1
            swiss_record[l][1] += 1

    dist = collections.Counter(f"{w}-{l}" for w, l in swiss_record.values())
    console.log(f"Swiss final records: {dict(sorted(dist.items(), reverse=True))}")
    require(dist == collections.Counter({"4-0": 1, "4-1": 2, "3-2": 5,
                                         "2-3": 5, "1-4": 2, "0-4": 1}),
            f"Swiss record distribution {dict(dist)} is not the forced 1/2/5/5/2/1 that "
            "the format implies — the format reading is wrong")

    direct = [t for t, (w, l) in swiss_record.items() if w == 4]
    elim_winners = [s["winner"] for s in rounds[6]]
    playoffs = direct + elim_winners
    require(len(playoffs) == 8, f"{len(playoffs)} teams qualified for the main event, expected 8")

    payload = {
        "league_id": LEAGUE_ID,
        "teams": {str(t): n for t, n in names.items()},
        "n_games": len(games),
        "series": series,
        "round_shape": shape,
        "swiss_record": {str(t): f"{w}-{l}" for t, (w, l) in swiss_record.items()},
        "final_record": {str(t): f"{w}-{l}" for t, (w, l) in record.items()},
        "direct_to_playoffs": [{"team_id": t, "team": names[t]} for t in direct],
        "via_elimination_round": [{"team_id": t, "team": names[t]} for t in elim_winners],
        "playoff_field": [{"team_id": t, "team": names[t]} for t in playoffs],
        "eliminated": [{"team_id": t, "team": names[t],
                        "record": f"{record[t][0]}-{record[t][1]}"}
                       for t in names if t not in playoffs],
    }
    (DATA / "ti2026_groupstage.json").write_text(json.dumps(payload, indent=2, default=str))
    console.log(f"direct to playoffs: {[names[t] for t in direct]}")
    console.log(f"via elimination round: {[names[t] for t in elim_winners]}")
    console.log(f"[green]wrote[/] {DATA/'ti2026_groupstage.json'}")


if __name__ == "__main__":
    main()
