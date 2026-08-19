"""Reconcile team identity, and derive roster changes.

Two jobs, both driven by who actually played rather than by team names:

1. **Identity.** OpenDota team_ids fragment a single competitive entity. Union-find over
   5-man core rosters merges them (see `[identity]` in config.toml for the calibration).
   Without this, Tundra Esports' 585 games and 1w Team's current form are two unrelated
   near-empty ratings, and LGD's live team_id looks dormant since April.

2. **Roster changes.** Reconstructed at monthly granularity from actual lineups, to feed
   the Elo roster-shock term. Monthly is a real limitation and is recorded as such — a
   mid-month swap is attributed to the month boundary.

Run: python -m src.transform.identity
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timezone

import duckdb

from ..common import DATA, DB_PATH, RAW, console, load_config, load_env, opendota_explorer, require
from ..ingest.opendota import window_bounds

MAP_FILE = DATA / "team_identity.json"
CORES_FILE = DATA / "entity_cores.json"


def fetch_monthly_rosters(cfg, env) -> list[dict]:
    """(team_id, account_id, month) -> games. Cached like every other pull."""
    start, end = window_bounds(cfg)
    sql = f"""
    SELECT tm.team_id, pm.account_id,
           to_char(to_timestamp(m.start_time), 'YYYY-MM') AS month,
           count(*) AS games
    FROM team_match tm
    JOIN matches m ON m.match_id = tm.match_id
    JOIN player_matches pm ON pm.match_id = tm.match_id
                          AND tm.radiant = (pm.player_slot < 128)
    WHERE m.start_time >= {start} AND m.start_time < {end}
      AND tm.team_id IS NOT NULL AND tm.team_id <> 0
      AND pm.account_id IS NOT NULL
    GROUP BY 1, 2, 3
    """
    return opendota_explorer(sql, cfg, env, label="monthly_rosters")


def build_cores(rows: list[dict], core_size: int) -> dict[int, set[int]]:
    by_team: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        by_team[int(r["team_id"])][int(r["account_id"])] += int(r["games"])
    return {
        tid: {p for p, _ in sorted(players.items(), key=lambda kv: -kv[1])[:core_size]}
        for tid, players in by_team.items()
    }


def merge_identities(cores: dict[int, set[int]], threshold: int) -> dict[int, int]:
    """Union-find over shared core players. Returns team_id -> canonical_id."""
    parent = {t: t for t in cores}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    index: dict[int, set[int]] = defaultdict(set)
    for tid, ps in cores.items():
        for p in ps:
            index[p].add(tid)

    seen: set[tuple[int, int]] = set()
    for tid, ps in cores.items():
        for other in {o for p in ps for o in index[p] if o != tid}:
            key = (min(tid, other), max(tid, other))
            if key in seen:
                continue
            seen.add(key)
            if len(ps & cores[other]) >= threshold:
                union(tid, other)

    clusters: dict[int, list[int]] = defaultdict(list)
    for tid in cores:
        clusters[find(tid)].append(tid)

    # Canonical id = the member with the most games, so the dominant history keeps its id.
    return {tid: root for root, members in clusters.items() for tid in members}


def canonical_by_volume(mapping: dict[int, int], game_counts: dict[int, int]) -> dict[int, int]:
    groups: dict[int, list[int]] = defaultdict(list)
    for tid, root in mapping.items():
        groups[root].append(tid)
    out = {}
    for members in groups.values():
        canon = max(members, key=lambda t: (game_counts.get(t, 0), t))
        for m in members:
            out[m] = canon
    return out


def detect_roster_changes(rows, mapping, core_size) -> list[dict]:
    """Month-over-month lineup deltas per canonical entity."""
    per: dict[int, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for r in rows:
        canon = mapping.get(int(r["team_id"]), int(r["team_id"]))
        per[canon][r["month"]][int(r["account_id"])] += int(r["games"])

    changes = []
    for canon, months in per.items():
        prev: set[int] | None = None
        for month in sorted(months):
            lineup = {
                p for p, _ in sorted(months[month].items(), key=lambda kv: -kv[1])[:core_size]
            }
            if len(lineup) < core_size:
                continue  # partial month; not enough signal to call a change
            if prev is not None and lineup != prev:
                out_, in_ = prev - lineup, lineup - prev
                if out_ or in_:
                    y, m = month.split("-")
                    changes.append({
                        "team_id": canon,
                        "change_date": date(int(y), int(m), 1),
                        "players_out": len(out_),
                        "players_in": len(in_),
                        "source": "opendota_monthly_lineup",
                    })
            prev = lineup
    return changes


def main() -> None:
    cfg, env = load_config(), load_env()
    console.rule("[bold]Team identity reconciliation")
    ident = cfg["identity"]

    rows = fetch_monthly_rosters(cfg, env)
    cores = build_cores(rows, ident["roster_core_size"])

    log = json.loads((RAW / "match_log.json").read_text())
    counts: dict[int, int] = defaultdict(int)
    for r in log:
        counts[int(r["radiant_team_id"])] += 1
        counts[int(r["dire_team_id"])] += 1

    raw_map = merge_identities(cores, ident["merge_min_shared_players"])
    mapping = canonical_by_volume(raw_map, counts)

    n_entities = len(set(mapping.values()))
    console.log(f"{len(cores):,} team_ids -> {n_entities:,} entities "
                f"(threshold {ident['merge_min_shared_players']} shared core players)")

    changes = detect_roster_changes(rows, mapping, ident["roster_core_size"])
    console.log(f"detected {len(changes):,} roster changes (monthly granularity)")

    # Core roster per merged entity, pooled across all of its team_ids. Team resolution
    # matches TI rosters against these, not against raw team_ids — a player making a few
    # stand-in appearances for an unrelated org must not outvote an actual roster match.
    pooled: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    last_seen: dict[int, str] = {}
    for r in rows:
        canon = mapping.get(int(r["team_id"]), int(r["team_id"]))
        pooled[canon][int(r["account_id"])] += int(r["games"])
        last_seen[canon] = max(last_seen.get(canon, ""), r["month"])
    entity_cores = {
        str(canon): {
            "core": [p for p, _ in sorted(pl.items(), key=lambda kv: -kv[1])
                     [: ident["roster_core_size"]]],
            "games": sum(pl.values()),
            "last_month": last_seen[canon],
        }
        for canon, pl in pooled.items()
    }
    CORES_FILE.write_text(json.dumps(entity_cores, indent=2))

    MAP_FILE.write_text(json.dumps({str(k): v for k, v in mapping.items()}, indent=2))
    apply_to_db(mapping, changes)
    console.log(f"[green]wrote[/] {MAP_FILE}, {CORES_FILE}; remapped games/series in {DB_PATH}")


def apply_to_db(mapping: dict[int, int], changes: list[dict]) -> None:
    """Rewrite games/series onto canonical ids, keeping team_a_id < team_b_id."""
    import pandas as pd

    con = duckdb.connect(str(DB_PATH))
    mdf = pd.DataFrame({"raw": list(mapping.keys()), "canon": list(mapping.values())})  # noqa: F841
    con.execute("CREATE OR REPLACE TABLE team_identity AS SELECT * FROM mdf")

    for table in ("games", "series"):
        con.execute(f"""
            CREATE OR REPLACE TABLE {table}_tmp AS
            SELECT * REPLACE (
                least(COALESCE(ma.canon, {table}.team_a_id),
                      COALESCE(mb.canon, {table}.team_b_id)) AS team_a_id,
                greatest(COALESCE(ma.canon, {table}.team_a_id),
                         COALESCE(mb.canon, {table}.team_b_id)) AS team_b_id
            )
            FROM {table}
            LEFT JOIN team_identity ma ON ma.raw = {table}.team_a_id
            LEFT JOIN team_identity mb ON mb.raw = {table}.team_b_id
        """)
        con.execute(f"DROP TABLE {table}")
        con.execute(f"ALTER TABLE {table}_tmp RENAME TO {table}")

    # winner_id must be remapped too, and games where both sides collapse to the same
    # entity (an org's two squads meeting) cannot be rated — drop them, counted.
    con.execute("""
        UPDATE games SET winner_id = COALESCE(
            (SELECT canon FROM team_identity WHERE raw = games.winner_id), winner_id)
    """)
    dropped = con.execute(
        "SELECT count(*) FROM games WHERE team_a_id = team_b_id").fetchone()[0]
    con.execute("DELETE FROM games WHERE team_a_id = team_b_id")
    con.execute("DELETE FROM series WHERE team_a_id = team_b_id")
    if dropped:
        console.log(f"[yellow]dropped {dropped} games where both sides map to one entity[/]")

    con.execute("DELETE FROM roster_changes")
    if changes:
        cdf = pd.DataFrame(changes)  # noqa: F841
        con.execute("INSERT INTO roster_changes SELECT team_id, change_date, "
                    "players_out, players_in, source FROM cdf")
    con.close()


if __name__ == "__main__":
    main()
