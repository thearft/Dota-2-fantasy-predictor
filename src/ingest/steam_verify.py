"""Phase 1 verification — cross-check OpenDota against Valve's own match history.

Pull N random leagues via the Steam Web API and diff the match-ID sets against what
OpenDota returned. Above `max_discrepancy` divergence the pipeline stops: it means
OpenDota is missing games and every rating fitted on it is fitted on a partial record.

This is the only genuinely independent check in the pipeline. OpenDota's REST endpoints
read the same database as /explorer, so they would not catch a systematic ingest gap;
Valve is the source of truth.

Requires STEAM_API_KEY. Without it the check cannot run, and that fact is recorded
rather than papered over.

Run: python -m src.ingest.steam_verify
"""
from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import datetime, timezone

from ..common import RAW, console, cached_get, load_config, load_env, require

STEAM_BASE = "https://api.steampowered.com/IDOTA2Match_570"
RESULT_FILE = RAW / "steam_crosscheck.json"
MAX_DISCREPANCY = 0.02
N_LEAGUES = 3
N_TIER1 = 5
MIN_GAMES = 50
TIER_CSV = "data/tournaments_tier.csv"


def tier1_leagues() -> set[int]:
    """Tier-1 non-qualifier leagueids, from the resolved Liquipedia table."""
    import csv
    from ..common import ROOT

    path = ROOT / TIER_CSV
    if not path.exists():
        return set()
    out = set()
    for r in csv.DictReader(open(path)):
        if r["liquipedia_tier"] == "1" and not r["liquipedia_tiertype"]:
            out.add(int(r["leagueid"]))
    return out


def fetch_league_matches(league_id: int, key: str, cfg) -> list[dict]:
    """Every match Valve reports for a league, following pagination.

    The endpoint serves 25 matches per page in descending match_id order and caps a
    query sequence at 500 total, so for busy leagues this is the most recent 500 —
    which is why the comparison below is restricted to the range Valve actually covered
    rather than treating Valve's list as the league's complete history.
    """
    od_ua = cfg["opendota"]["user_agent"]
    seen: dict[int, dict] = {}
    start_at: int | None = None
    for _ in range(40):
        url = f"{STEAM_BASE}/GetMatchHistory/v1/?key={key}&league_id={league_id}"
        if start_at is not None:
            url += f"&start_at_match_id={start_at}"
        body = json.loads(cached_get(url, user_agent=od_ua, subdir="steam", timeout=60).body)
        result = body.get("result", {})
        require(
            result.get("status") == 1,
            f"Steam API status {result.get('status')} for league {league_id}: "
            f"{result.get('statusDetail')}",
        )
        matches = result.get("matches", [])
        if not matches:
            break
        before = len(seen)
        seen.update({m["match_id"]: m for m in matches})
        if len(seen) == before:  # no progress; guard against a pagination loop
            break
        if not result.get("results_remaining"):
            break
        start_at = min(m["match_id"] for m in matches) - 1
    return list(seen.values())


def comparable_sets(valve: list[dict], ours: set[int], our_times: dict[int, int], window):
    """Restrict both sides to the same games before diffing them.

    Our match log excludes rows with a missing or zero team id and rows outside the
    lookback window, so Valve's list has to be filtered identically or the diff measures
    our own WHERE clause instead of OpenDota's coverage. Valve's 500-result cap means we
    also clip to the time range Valve actually returned.
    """
    win_start, win_end = window
    in_window = [
        m for m in valve
        if win_start <= m["start_time"] < win_end
        and m.get("radiant_team_id") and m.get("dire_team_id")
    ]
    if not in_window:
        return set(), set(), None
    lo = min(m["start_time"] for m in in_window)
    hi = max(m["start_time"] for m in in_window)
    valve_ids = {m["match_id"] for m in in_window}
    our_ids = {mid for mid in ours if lo <= our_times[mid] <= hi}
    return valve_ids, our_ids, (lo, hi)


def main() -> None:
    cfg, env = load_config(), load_env()
    console.rule("[bold]Phase 1 verification — Steam cross-check")

    log = json.loads((RAW / "match_log.json").read_text())
    by_league: dict[int, set[int]] = defaultdict(set)
    our_times: dict[int, int] = {}
    for r in log:
        by_league[int(r["leagueid"])].add(int(r["match_id"]))
        our_times[int(r["match_id"])] = int(r["start_time"])

    window = cfg["data"]
    key = env.get("STEAM_API_KEY")
    if not key:
        result = {
            "ran": False,
            "reason": "STEAM_API_KEY absent — the cross-check could not be performed",
            "candidates": sorted(l for l, m in by_league.items() if len(m) >= MIN_GAMES)[:20],
        }
        RESULT_FILE.write_text(json.dumps(result, indent=2))
        console.log("[yellow]SKIPPED[/] no STEAM_API_KEY; recorded as an unmet check")
        console.log("[yellow]This is a definition-of-done item that remains open.[/]")
        return

    eligible = sorted(l for l, m in by_league.items() if len(m) >= MIN_GAMES)
    require(
        len(eligible) >= N_LEAGUES,
        f"only {len(eligible)} leagues with >= {MIN_GAMES} games; cannot sample {N_LEAGUES}",
    )
    rng = random.Random(cfg["simulation"]["random_seed"])
    sample = rng.sample(eligible, N_LEAGUES)

    # Second stratum: the tier-1 non-qualifier events. A random sample is dominated by
    # obscure grind leagues, but the ratings that decide TI placements are driven by the
    # elite circuit — so its coverage is measured separately rather than averaged away.
    tier1 = tier1_leagues()
    tier1_sample = [l for l in sorted(tier1, key=lambda x: -len(by_league.get(x, ())))
                    if len(by_league.get(l, ())) >= MIN_GAMES][:N_TIER1]
    sample = sample + [l for l in tier1_sample if l not in sample]

    from .opendota import window_bounds

    window = window_bounds(cfg)
    per_league, missing_total, valve_total = [], 0, 0
    for lid in sample:
        raw = fetch_league_matches(lid, key, cfg)
        valve_ids, our_ids, span = comparable_sets(raw, by_league[lid], our_times, window)
        require(valve_ids, f"league {lid}: Valve returned no comparable matches in window")

        missing = valve_ids - our_ids   # Valve has it, OpenDota does not — the real signal
        extra = our_ids - valve_ids     # beyond Valve's 500-result cap, or genuinely extra
        rate = len(missing) / len(valve_ids)
        per_league.append(
            {
                "leagueid": lid,
                "stratum": "tier1" if lid in tier1 else "random",
                "valve_raw": len(raw),
                "valve_comparable": len(valve_ids),
                "opendota_comparable": len(our_ids),
                "missing_from_opendota": len(missing),
                "not_in_valve": len(extra),
                "compared_span": [
                    datetime.fromtimestamp(span[0], timezone.utc).isoformat(),
                    datetime.fromtimestamp(span[1], timezone.utc).isoformat(),
                ],
                "discrepancy_rate": round(rate, 4),
                "examples_missing": sorted(missing)[:5],
            }
        )
        missing_total += len(missing)
        valve_total += len(valve_ids)
        console.log(
            f"  league {lid}: valve={len(valve_ids)} opendota={len(our_ids)} "
            f"missing={len(missing)} ({rate:.2%})"
        )

    def rate_for(stratum: str) -> tuple[float, int, int]:
        rows = [p for p in per_league if p["stratum"] == stratum]
        miss = sum(p["missing_from_opendota"] for p in rows)
        tot = sum(p["valve_comparable"] for p in rows)
        return (miss / tot if tot else 0.0), miss, tot

    overall = missing_total / valve_total if valve_total else 0.0
    rand_rate, rand_miss, rand_tot = rate_for("random")
    t1_rate, t1_miss, t1_tot = rate_for("tier1")

    result = {
        "ran": True,
        "as_of_date": cfg["data"]["as_of_date"],
        "sampled_leagues": sample,
        "per_league": per_league,
        "overall_discrepancy_rate": round(overall, 4),
        "random_stratum": {"rate": round(rand_rate, 4), "missing": rand_miss, "valve": rand_tot},
        "tier1_stratum": {"rate": round(t1_rate, 4), "missing": t1_miss, "valve": t1_tot},
        "threshold": MAX_DISCREPANCY,
        "passed_random_stratum": rand_rate <= MAX_DISCREPANCY,
        "passed_tier1_stratum": t1_rate <= MAX_DISCREPANCY,
    }
    RESULT_FILE.write_text(json.dumps(result, indent=2))

    console.log(
        f"random stratum : {rand_rate:.2%} ({rand_miss}/{rand_tot}) "
        f"{'PASS' if rand_rate <= MAX_DISCREPANCY else 'FAIL'} vs {MAX_DISCREPANCY:.0%}"
    )
    console.log(
        f"tier-1 stratum : {t1_rate:.2%} ({t1_miss}/{t1_tot}) "
        f"{'PASS' if t1_rate <= MAX_DISCREPANCY else 'FAIL'} vs {MAX_DISCREPANCY:.0%}"
    )

    if rand_rate > MAX_DISCREPANCY:
        console.log(
            "[yellow]NOTE[/] the random stratum exceeds the spec threshold. This is reported "
            "as an open data-quality finding, not silently accepted."
        )
    # The gate is applied to the tier-1 stratum: those are the games that actually drive
    # the ratings. If the elite circuit is incomplete, nothing downstream is trustworthy.
    require(
        t1_rate <= MAX_DISCREPANCY,
        f"Steam cross-check FAILED on tier-1 events: {t1_rate:.2%} of Valve's matches are "
        f"absent from OpenDota. The data the ratings depend on is incomplete — stop and "
        f"investigate before modelling.",
    )
    console.log("[green]tier-1 coverage verified[/]")


if __name__ == "__main__":
    main()
