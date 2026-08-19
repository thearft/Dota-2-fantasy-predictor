"""Phase 1 — acquire the match log.

Path A (used): one OpenDota /explorer query for the whole window. Phase 0 confirmed
raw SQL still works and that a 100k-row response comes back uncapped, so no pagination.

Path B (implemented, not exercised): /leagues + /leagues/{id}/matches loop, for the day
the explorer goes away.

The §3 draft query was corrected against the live schema:
  - `matches.start_time` is bigint epoch seconds, not a timestamp.
  - `matches.leagueid` is integer while `leagues.leagueid` is bigint (join still fine).
  - added `series_id`/`series_type`, which Phase 0 found do exist — Valve's own series
    grouping beats reconstructing it from time gaps.
  - added a LEFT JOIN to `match_patch` so `patch` is real data rather than NULL.

Run: python -m src.ingest.opendota
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from ..common import RAW, console, cached_get, load_config, load_env, opendota_explorer, require

MATCH_LOG = RAW / "match_log.json"
LEAGUE_LIST = RAW / "league_list.json"


def window_bounds(cfg) -> tuple[int, int]:
    """(start_epoch, end_epoch) for the lookback window, from the pinned as-of date."""
    as_of = datetime.fromisoformat(cfg["data"]["as_of_date"]).replace(tzinfo=timezone.utc)
    months = cfg["data"]["lookback_months"]
    start = as_of - timedelta(days=int(months * 30.4375))
    return int(start.timestamp()), int(as_of.timestamp())


def match_log_sql(cfg) -> str:
    start, end = window_bounds(cfg)
    return f"""
SELECT
  m.match_id,
  m.start_time,
  m.leagueid,
  l.name            AS league_name,
  l.tier            AS league_tier,
  m.radiant_team_id,
  m.dire_team_id,
  m.radiant_win,
  m.duration,
  m.series_id,
  m.series_type,
  m.radiant_score,
  m.dire_score,
  mp.patch
FROM matches m
JOIN leagues l ON l.leagueid = m.leagueid
LEFT JOIN match_patch mp ON mp.match_id = m.match_id
WHERE m.start_time >= {start}
  AND m.start_time <  {end}
  AND m.radiant_team_id IS NOT NULL
  AND m.dire_team_id   IS NOT NULL
  AND m.radiant_team_id <> 0
  AND m.dire_team_id   <> 0
  AND m.radiant_win IS NOT NULL
ORDER BY m.start_time
""".strip()


def league_list_sql(cfg) -> str:
    start, end = window_bounds(cfg)
    return f"""
SELECT l.leagueid, l.name, l.tier, count(*) AS games,
       min(m.start_time) AS first_ts, max(m.start_time) AS last_ts
FROM matches m JOIN leagues l ON l.leagueid = m.leagueid
WHERE m.start_time >= {start}
  AND m.start_time <  {end}
  AND m.radiant_team_id IS NOT NULL
  AND m.dire_team_id   IS NOT NULL
  AND m.radiant_team_id <> 0
  AND m.dire_team_id   <> 0
GROUP BY l.leagueid, l.name, l.tier
ORDER BY games DESC
""".strip()


def assert_coverage(rows: list[dict], cfg) -> dict:
    """Fail loudly on row counts, date coverage and team-ID resolution."""
    start, end = window_bounds(cfg)
    require(len(rows) >= 3000, f"only {len(rows)} games ingested; definition of done needs >= 3,000")

    times = [int(r["start_time"]) for r in rows]
    lo, hi = min(times), max(times)
    span_days = (hi - lo) / 86400
    require(span_days >= 365, f"match log spans only {span_days:.0f} days; need >= 12 months")
    require(lo >= start, f"row before window start: {lo} < {start}")
    require(hi < end, f"row after window end: {hi} >= {end}")

    # Every row must resolve both teams and a winner — no partial rows survive ingest.
    bad = [
        r["match_id"] for r in rows
        if not r["radiant_team_id"] or not r["dire_team_id"] or r["radiant_win"] is None
    ]
    require(not bad, f"{len(bad)} rows with unresolved team id or winner, e.g. {bad[:5]}")

    self_play = [r["match_id"] for r in rows if r["radiant_team_id"] == r["dire_team_id"]]
    require(not self_play, f"{len(self_play)} rows where a team plays itself, e.g. {self_play[:5]}")

    dupes = len(rows) - len({r["match_id"] for r in rows})
    require(dupes == 0, f"{dupes} duplicate match_ids in the log")

    # Monthly coverage: a month-shaped hole means a silently truncated pull.
    months: dict[str, int] = {}
    for t in times:
        months[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")] = (
            months.get(datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m"), 0) + 1
        )
    expected = set()
    cur = datetime.fromtimestamp(lo, timezone.utc).replace(day=1)
    last = datetime.fromtimestamp(hi, timezone.utc)
    while cur <= last:
        expected.add(cur.strftime("%Y-%m"))
        cur = (cur + timedelta(days=32)).replace(day=1)
    empty = sorted(expected - set(months))
    require(not empty, f"months with zero games inside the window: {empty}")

    return {
        "n_games": len(rows),
        "first": datetime.fromtimestamp(lo, timezone.utc).isoformat(),
        "last": datetime.fromtimestamp(hi, timezone.utc).isoformat(),
        "span_days": round(span_days, 1),
        "n_leagues": len({r["leagueid"] for r in rows}),
        "n_teams": len({r["radiant_team_id"] for r in rows} | {r["dire_team_id"] for r in rows}),
        "months": dict(sorted(months.items())),
        "missing_patch": sum(1 for r in rows if not r.get("patch")),
        "missing_series_id": sum(1 for r in rows if not r.get("series_id")),
    }


# ------------------------------------------------------------------ Path B


def fetch_via_endpoint_loop(cfg, env) -> list[dict]:
    """Fallback for when /explorer stops accepting SQL. Not used while Path A works."""
    import time

    od = cfg["opendota"]
    start, end = window_bounds(cfg)
    leagues = json.loads(
        cached_get(f"{od['base_url']}/leagues", user_agent=od["user_agent"], subdir="opendota").body
    )
    keep = [l for l in leagues if l.get("tier") in ("premium", "professional")]
    console.log(f"path B: {len(keep)} premium/professional leagues")

    delay = 60.0 / od["requests_per_min"]
    rows: list[dict] = []
    for n, lg in enumerate(keep, 1):
        body = cached_get(
            f"{od['base_url']}/leagues/{lg['leagueid']}/matches",
            user_agent=od["user_agent"],
            subdir="opendota",
            min_interval_s=delay,
        )
        for m in json.loads(body.body):
            if start <= m.get("start_time", 0) < end:
                rows.append({**m, "leagueid": lg["leagueid"], "league_name": lg.get("name"),
                             "league_tier": lg.get("tier")})
        if n % 25 == 0:
            console.log(f"  path B {n}/{len(keep)}")
        time.sleep(0)
    return rows


def main() -> None:
    cfg, env = load_config(), load_env()
    console.rule("[bold]Phase 1 — ingest match log")
    start, end = window_bounds(cfg)
    console.log(
        f"window {datetime.fromtimestamp(start, timezone.utc).date()} .. "
        f"{datetime.fromtimestamp(end, timezone.utc).date()} "
        f"({cfg['data']['lookback_months']} months, pinned to as_of_date)"
    )

    leagues = opendota_explorer(league_list_sql(cfg), cfg, env, label="league_list")
    LEAGUE_LIST.parent.mkdir(parents=True, exist_ok=True)
    LEAGUE_LIST.write_text(json.dumps(leagues))

    rows = opendota_explorer(match_log_sql(cfg), cfg, env, label="match_log")
    stats = assert_coverage(rows, cfg)
    MATCH_LOG.write_text(json.dumps(rows))

    console.log(
        f"[green]OK[/] {stats['n_games']:,} games | {stats['n_leagues']} leagues | "
        f"{stats['n_teams']} teams | {stats['first'][:10]} .. {stats['last'][:10]} "
        f"({stats['span_days']} days)"
    )
    console.log(
        f"missing patch: {stats['missing_patch']:,} | "
        f"missing series_id: {stats['missing_series_id']:,}"
    )
    (RAW / "ingest_stats.json").write_text(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
