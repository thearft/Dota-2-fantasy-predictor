"""Resolve OpenDota leagueids to Liquipedia tournaments, for tier and LAN/online.

Why this exists: OpenDota's own `leagues.tier` is not usable as a quality signal in this
era. The same competition appears as `professional` in its 2024-25 season and `excluded`
in its 2025-26 season, and DreamLeague sits in the same bucket as amateur grind leagues.
Tier weighting is the only thing protecting the ratings from qualifier inflation
(TI2026_MODEL.md §13), so it has to come from a source that actually maintains it.

Liquipedia's `Infobox league` carries `liquipediatier` and `type` (Offline/Online). The
mapping from leagueid to page is derived by full-text search on `insource:"leagueid=N"`
and then *confirmed by parsing the leagueid back out of the page content* — search
ranking is never trusted on its own.

A league that cannot be resolved gets tier NULL and `data_quality='missing_tier'`.
It never gets a plausible-looking default (hard rule 2).

Run: python -m src.ingest.liquipedia
"""
from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

from ..common import DATA, console, cached_get, load_config, require

TIER_CSV = DATA / "tournaments_tier.csv"
SEARCH_LIMIT = 5
TITLE_BATCH = 50


def _api(cfg, params: dict) -> dict:
    lp = cfg["liquipedia"]
    url = lp["base_url"] + "?" + urllib.parse.urlencode({**params, "format": "json"})
    resp = cached_get(
        url,
        user_agent=lp["user_agent"],
        subdir="liquipedia",
        timeout=90,
        min_interval_s=lp["min_seconds_between_requests"],
    )
    payload = json.loads(resp.body)
    require(
        "error" not in payload,
        f"Liquipedia API error: {payload.get('error', {}).get('info', '')[:200]}",
    )
    return payload


def search_leagueid(leagueid: int, cfg) -> list[str]:
    """Candidate page titles whose source contains this leagueid."""
    payload = _api(
        cfg,
        {
            "action": "query",
            "list": "search",
            "srsearch": f'insource:"leagueid={leagueid}"',
            "srlimit": SEARCH_LIMIT,
            "srnamespace": 0,
        },
    )
    return [hit["title"] for hit in payload.get("query", {}).get("search", [])]


def fetch_pages(titles: list[str], cfg) -> dict[str, str]:
    """Batch-fetch wikitext for up to TITLE_BATCH titles per request."""
    out: dict[str, str] = {}
    for i in range(0, len(titles), TITLE_BATCH):
        batch = titles[i : i + TITLE_BATCH]
        payload = _api(
            cfg,
            {
                "action": "query",
                "prop": "revisions",
                "rvprop": "content",
                "rvslots": "main",
                "titles": "|".join(batch),
            },
        )
        for page in payload.get("query", {}).get("pages", {}).values():
            if "revisions" in page:
                out[page["title"]] = page["revisions"][0]["slots"]["main"]["*"]
    return out


def _field(wikitext: str, name: str) -> str | None:
    m = re.search(rf"\|\s*{name}\s*=\s*([^\n|]*)", wikitext)
    if not m:
        return None
    v = m.group(1).strip()
    return v or None


def parse_tournament(wikitext: str) -> dict | None:
    """Pull the fields we need out of an Infobox league. Returns None if absent."""
    if "Infobox league" not in wikitext:
        return None
    leagueid = _field(wikitext, "leagueid")
    if not leagueid or not leagueid.isdigit():
        return None
    typ = (_field(wikitext, "type") or "").lower()
    if typ.startswith("offline"):
        is_lan = True
    elif typ.startswith("online"):
        is_lan = False
    else:
        is_lan = None  # unknown stays unknown
    return {
        "leagueid": int(leagueid),
        "liquipedia_tier": _field(wikitext, "liquipediatier"),
        "liquipedia_tiertype": _field(wikitext, "liquipediatiertype"),
        "is_lan": is_lan,
        "type_raw": typ or None,
        "publishertier": _field(wikitext, "publishertier"),
    }


def build(leagueids: list[int], cfg) -> dict[int, dict]:
    console.log(f"resolving {len(leagueids)} leagueids against Liquipedia (cached)")
    candidates: dict[int, list[str]] = {}
    for n, lid in enumerate(leagueids, 1):
        candidates[lid] = search_leagueid(lid, cfg)
        if n % 25 == 0:
            console.log(f"  searched {n}/{len(leagueids)}")

    all_titles = sorted({t for ts in candidates.values() for t in ts})
    console.log(f"fetching {len(all_titles)} candidate pages")
    pages = fetch_pages(all_titles, cfg)

    # Build leagueid -> meta from parsed page content, not from search ranking.
    by_id: dict[int, dict] = {}
    for title, wikitext in pages.items():
        meta = parse_tournament(wikitext)
        if meta:
            meta["page"] = title
            by_id[meta["leagueid"]] = meta

    resolved = {lid: by_id[lid] for lid in leagueids if lid in by_id}
    console.log(f"[green]resolved[/] {len(resolved)}/{len(leagueids)} leagues")
    return resolved


def main() -> None:
    cfg = load_config()
    league_file = DATA / "raw" / "league_list.json"
    require(
        league_file.exists(),
        f"{league_file} missing — run `python -m src.ingest.opendota` first",
    )
    leagues = json.loads(league_file.read_text())
    leagueids = [int(r["leagueid"]) for r in leagues]

    resolved = build(leagueids, cfg)

    import csv

    with open(TIER_CSV, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            ["leagueid", "opendota_name", "opendota_tier", "games",
             "liquipedia_page", "liquipedia_tier", "liquipedia_tiertype", "is_lan", "type_raw"]
        )
        for r in leagues:
            lid = int(r["leagueid"])
            m = resolved.get(lid)
            w.writerow(
                [
                    lid, r["name"], r["tier"], r["games"],
                    m["page"] if m else "",
                    m["liquipedia_tier"] if m else "",
                    m["liquipedia_tiertype"] if m else "",
                    "" if not m or m["is_lan"] is None else int(m["is_lan"]),
                    m["type_raw"] if m else "",
                ]
            )
    console.log(f"[green]wrote[/] {TIER_CSV}")

    covered = sum(r["games"] for r in leagues if int(r["leagueid"]) in resolved)
    total = sum(r["games"] for r in leagues)
    console.log(f"tier coverage: {covered:,}/{total:,} games ({100*covered/total:.1f}%)")


if __name__ == "__main__":
    main()
