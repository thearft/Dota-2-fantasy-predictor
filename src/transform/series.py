"""Phase 2/3 — reconstruct series and build the DuckDB schema.

The spec's plan was to cluster games by (leagueid, team-pair, time gap). Phase 0 found
that OpenDota exposes Valve's own `series_id`/`series_type`, so that is used as ground
truth and clustering is the fallback for the 51 games that lack one. Valve's grouping is
strictly better: it does not guess, and it survives back-to-back series between the same
two teams inside the gap window.

`series_type` was decoded empirically from the observed games-per-series distribution,
not assumed:
    type 0 -> Bo1  (max 1 game observed)
    type 3 -> Bo2  (max 2)
    type 1 -> Bo3  (max 3)
    type 2 -> Bo5  (max 5)

Ratings are fitted on games (~2.5x the observations); evaluation is on series.

Run: python -m src.transform.series
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import datetime, timezone

import duckdb

from ..common import DATA, DB_PATH, RAW, ROOT, console, load_config, require

TIER_CSV = ROOT / "data" / "tournaments_tier.csv"

# Decoded from data, see module docstring.
SERIES_TYPE_TO_BO = {0: 1, 1: 3, 2: 5, 3: 2}


def tier_key(liquipedia_tier: str, tiertype: str) -> str:
    """Config key for this league's tier weight. Unresolved stays 'unknown'."""
    if not liquipedia_tier:
        return "unknown"
    tt = (tiertype or "").strip().lower().replace(" ", "")
    if "showmatch" in tt:
        return "showmatch"
    base = f"tier{liquipedia_tier.strip()}"
    if "qualifier" in tt:
        return f"{base}_qualifier"
    return base


def load_tiers() -> dict[int, dict]:
    require(TIER_CSV.exists(), f"{TIER_CSV} missing — run `python -m src.ingest.liquipedia`")
    out = {}
    for r in csv.DictReader(open(TIER_CSV)):
        lid = int(r["leagueid"])
        is_lan = None if r["is_lan"] == "" else bool(int(r["is_lan"]))
        out[lid] = {
            "tier": tier_key(r["liquipedia_tier"], r["liquipedia_tiertype"]),
            "liquipedia_tier": r["liquipedia_tier"] or None,
            "is_lan": is_lan,
            "resolved": bool(r["liquipedia_page"]),
        }
    return out


def build_games(log: list[dict], tiers: dict[int, dict]) -> list[dict]:
    games = []
    for r in log:
        rad, dire = int(r["radiant_team_id"]), int(r["dire_team_id"])
        a, b = (rad, dire) if rad < dire else (dire, rad)
        radiant_won = bool(r["radiant_win"])
        winner = rad if radiant_won else dire
        meta = tiers.get(int(r["leagueid"]), {})

        flags = []
        if not meta.get("resolved"):
            flags.append("missing_tier")
        if meta.get("is_lan") is None:
            flags.append("missing_lan")
        if not r.get("patch"):
            flags.append("missing_patch")

        games.append(
            {
                "match_id": int(r["match_id"]),
                "series_id": None,  # filled in by assign_series
                "start_time": datetime.fromtimestamp(int(r["start_time"]), timezone.utc),
                "team_a_id": a,
                "team_b_id": b,
                "team_a_is_radiant": (a == rad),
                "winner_id": winner,
                "leagueid": int(r["leagueid"]),
                "tier": meta.get("tier", "unknown"),
                "is_lan": meta.get("is_lan"),
                "patch": r.get("patch") or None,
                "duration": int(r["duration"]) if r.get("duration") is not None else None,
                "valve_series_id": int(r["series_id"]) if r.get("series_id") else None,
                "valve_series_type": r.get("series_type"),
                "data_quality": ",".join(flags) if flags else "clean",
            }
        )
    return games


def assign_series(games: list[dict], cfg) -> tuple[list[dict], dict]:
    """Group games into series; Valve's series_id first, time-gap clustering as fallback."""
    gap_s = cfg["data"]["series_gap_hours"] * 3600
    max_size = cfg["data"]["max_cluster_size"]

    by_valve: dict[int, list[dict]] = defaultdict(list)
    orphans: list[dict] = []
    for g in games:
        (by_valve[g["valve_series_id"]] if g["valve_series_id"] else orphans).append(g)

    stats = {"valve_series": 0, "clustered_series": 0, "orphan_games": len(orphans),
             "split_inconsistent": 0}

    series_games: dict[str, list[dict]] = {}

    for sid, gs in by_valve.items():
        # A Valve series_id must map to one league and one team-pair. A handful do not
        # (id reuse); those are split by (league, pair) rather than trusted or dropped.
        keys = {(g["leagueid"], g["team_a_id"], g["team_b_id"]) for g in gs}
        if len(keys) == 1:
            series_games[f"v{sid}"] = gs
            stats["valve_series"] += 1
        else:
            stats["split_inconsistent"] += 1
            for i, key in enumerate(sorted(keys)):
                part = [g for g in gs if (g["leagueid"], g["team_a_id"], g["team_b_id"]) == key]
                series_games[f"v{sid}_{i}"] = part
                stats["valve_series"] += 1

    # Fallback: gap-clustering, exactly as specified in §4.
    by_pair: dict[tuple, list[dict]] = defaultdict(list)
    for g in orphans:
        by_pair[(g["leagueid"], g["team_a_id"], g["team_b_id"])].append(g)
    for (lid, a, b), gs in by_pair.items():
        gs.sort(key=lambda g: g["start_time"])
        cluster, idx = [gs[0]], 0
        for prev, cur in zip(gs, gs[1:]):
            if (cur["start_time"] - prev["start_time"]).total_seconds() > gap_s:
                series_games[f"c{lid}_{a}_{b}_{idx}"] = cluster
                stats["clustered_series"] += 1
                idx += 1
                cluster = []
            cluster.append(cur)
        series_games[f"c{lid}_{a}_{b}_{idx}"] = cluster
        stats["clustered_series"] += 1

    series = []
    for sid, gs in series_games.items():
        gs.sort(key=lambda g: g["start_time"])
        for g in gs:
            g["series_id"] = sid
        a, b = gs[0]["team_a_id"], gs[0]["team_b_id"]
        score_a = sum(1 for g in gs if g["winner_id"] == a)
        score_b = sum(1 for g in gs if g["winner_id"] == b)

        stypes = {g["valve_series_type"] for g in gs if g["valve_series_type"] is not None}
        bo = SERIES_TYPE_TO_BO.get(next(iter(stypes))) if len(stypes) == 1 else None

        flags = []
        if len(gs) > max_size:
            flags.append("ambiguous_cluster_too_large")
        if bo is None:
            flags.append("bo_format_unknown")
        elif len(gs) > bo:
            # More games than the format allows: the series_id groups something we do not
            # understand. Do not force a split — flag it and keep it out of training.
            flags.append("ambiguous_more_games_than_format")
            bo = None
        if bo is not None:
            if bo == 2:
                # A Bo2 is not "first to N" — both games are played and 1-1 is a legitimate
                # final result, not an unfinished series. It is complete iff both games ran.
                if len(gs) < 2:
                    flags.append("incomplete_series")
                elif score_a == score_b:
                    flags.append("drawn_series")  # excluded from series-level win/loss scoring
            elif max(score_a, score_b) < bo // 2 + 1:
                flags.append("incomplete_series")
        if not gs[0]["valve_series_id"]:
            flags.append("inferred_by_clustering")

        series.append(
            {
                "series_id": sid,
                "start_time": gs[0]["start_time"],
                "team_a_id": a,
                "team_b_id": b,
                "score_a": score_a,
                "score_b": score_b,
                "n_games": len(gs),
                "bo_format": bo,
                "leagueid": gs[0]["leagueid"],
                "tier": gs[0]["tier"],
                "is_lan": gs[0]["is_lan"],
                "data_quality": ",".join(flags) if flags else "clean",
            }
        )

    ambiguous = [s for s in series if "ambiguous" in s["data_quality"]]
    stats["ambiguous_excluded"] = len(ambiguous)
    stats["incomplete"] = sum(1 for s in series if "incomplete_series" in s["data_quality"])
    return series, stats


def assert_phase2(games: list[dict], series: list[dict]) -> None:
    bad = [g["match_id"] for g in games if g["team_a_id"] == g["team_b_id"]]
    require(not bad, f"{len(bad)} games with the same team on both sides: {bad[:5]}")

    empty = [s["series_id"] for s in series if s["n_games"] == 0]
    require(not empty, f"{len(empty)} series with zero games: {empty[:5]}")

    by_series_league = defaultdict(set)
    for g in games:
        by_series_league[g["series_id"]].add(g["leagueid"])
    multi = [s for s, ls in by_series_league.items() if len(ls) != 1]
    require(not multi, f"{len(multi)} series mapping to != 1 league: {multi[:5]}")

    unassigned = [g["match_id"] for g in games if not g["series_id"]]
    require(not unassigned, f"{len(unassigned)} games not assigned to a series")

    total = sum(s["n_games"] for s in series)
    require(total == len(games), f"series game counts sum to {total}, expected {len(games)}")

    for s in series:
        require(
            s["score_a"] + s["score_b"] == s["n_games"],
            f"series {s['series_id']}: scores {s['score_a']}-{s['score_b']} != {s['n_games']} games",
        )


def write_db(games: list[dict], series: list[dict]) -> None:
    import pandas as pd

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = duckdb.connect(str(DB_PATH))
    con.execute("""
        CREATE TABLE games (
          match_id      BIGINT PRIMARY KEY,
          series_id     VARCHAR,
          start_time    TIMESTAMP,
          team_a_id     BIGINT,
          team_b_id     BIGINT,
          team_a_is_radiant BOOLEAN,
          winner_id     BIGINT,
          leagueid      BIGINT,
          tier          VARCHAR,
          is_lan        BOOLEAN,
          patch         VARCHAR,
          duration      INTEGER,
          data_quality  VARCHAR
        );
        CREATE TABLE series (
          series_id   VARCHAR PRIMARY KEY,
          start_time  TIMESTAMP,
          team_a_id   BIGINT,
          team_b_id   BIGINT,
          score_a     INTEGER,
          score_b     INTEGER,
          n_games     INTEGER,
          bo_format   INTEGER,
          leagueid    BIGINT,
          tier        VARCHAR,
          is_lan      BOOLEAN,
          data_quality VARCHAR
        );
        CREATE TABLE roster_changes (
          team_id       BIGINT,
          change_date   DATE,
          players_out   INTEGER,
          players_in    INTEGER,
          source        VARCHAR
        );
    """)
    gcols = ["match_id", "series_id", "start_time", "team_a_id", "team_b_id",
             "team_a_is_radiant", "winner_id", "leagueid", "tier", "is_lan", "patch",
             "duration", "data_quality"]
    scols = ["series_id", "start_time", "team_a_id", "team_b_id", "score_a", "score_b",
             "n_games", "bo_format", "leagueid", "tier", "is_lan", "data_quality"]
    gdf = pd.DataFrame(games)[gcols]      # noqa: F841 — referenced by duckdb
    sdf = pd.DataFrame(series)[scols]     # noqa: F841
    con.execute("INSERT INTO games SELECT * FROM gdf")
    con.execute("INSERT INTO series SELECT * FROM sdf")
    con.close()


def main() -> None:
    cfg = load_config()
    console.rule("[bold]Phase 2/3 — series reconstruction + schema")

    log = json.loads((RAW / "match_log.json").read_text())
    tiers = load_tiers()
    games = build_games(log, tiers)
    series, stats = assign_series(games, cfg)
    assert_phase2(games, series)
    write_db(games, series)

    bo_counts = defaultdict(int)
    for s in series:
        bo_counts[s["bo_format"]] += 1
    console.log(f"games {len(games):,} -> series {len(series):,}")
    console.log(
        f"  from Valve series_id: {stats['valve_series']:,} | "
        f"gap-clustered: {stats['clustered_series']:,} (from {stats['orphan_games']} orphan games)"
    )
    console.log(f"  inconsistent series_ids split by (league, pair): {stats['split_inconsistent']}")
    console.log(f"  bo_format: {dict(sorted(bo_counts.items(), key=lambda x: (x[0] is None, x[0])))}")
    console.log(
        f"  [yellow]ambiguous (excluded from training): {stats['ambiguous_excluded']:,}[/] | "
        f"incomplete: {stats['incomplete']:,}"
    )
    console.log(f"[green]wrote[/] {DB_PATH}")
    (RAW / "phase2_stats.json").write_text(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
