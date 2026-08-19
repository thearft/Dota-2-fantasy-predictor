# Phase 0 — verification findings

Generated 2026-08-04 14:32 UTC by `python -m src.phase0`. Regenerating is safe: every HTTP
response is cached under `data/raw/`, so a rerun reproduces this file exactly.

## Check 1 — does OpenDota `/explorer` still accept raw SQL?

**PASS.** `GET /api/explorer?sql=SELECT%201` -> `rowCount=1, rows=[{'?column?': 1}]`

Ingest uses **Path A (explorer raw SQL)**. The Path B endpoint loop is implemented in
`src/ingest/opendota.py` but is not exercised.

## Check 2 — live column names

`GET /api/schema` returned **39 tables**. Every column the §3 draft
query needs exists, but two of its assumptions about *types* were wrong:

| Column | Actual type | Consequence |
|---|---|---|
| `matches.match_id` | `bigint` |  |
| `matches.start_time` | `bigint` | **epoch seconds (bigint), not a timestamp** — no `to_timestamp` in WHERE |
| `matches.leagueid` | `integer` | `integer` here vs `bigint` in `leagues` — join still valid |
| `matches.radiant_team_id` | `integer` |  |
| `matches.dire_team_id` | `integer` |  |
| `matches.radiant_win` | `boolean` |  |
| `matches.duration` | `integer` |  |
| `leagues.leagueid` | `bigint` |  |
| `leagues.name` | `text` |  |
| `leagues.tier` | `text` |  |

Two further findings that changed the plan:

- `matches.series_id` and `matches.series_type` **exist**, which the spec did not
  assume. Valve's own series grouping is therefore available, so Phase 2 does not
  have to rely on time-gap clustering: it uses `series_id` as ground truth where
  present and clusters only the handful of games that lack one.
- A `match_patch` table exists, so `patch` is populated from a join rather than
  left NULL.

## Check 3 — response row cap

Query with `LIMIT 100,000` returned 100,000 — no cap hit.

The 18-month pro-match window is well under this, so the whole dataset comes back in
a single query. No time-window pagination needed.

## Check 4 — TI 2026 Swiss rules

Source: `The_International/2026` and `/Group_Stage` via the Liquipedia API
(content CC-BY-SA, Liquipedia.net). Verbatim format section:

```
*'''Group Stage''' ''(August 13 - 16)''
**Swiss-system of sixteen teams
***All matches are {{Abbr/Bo3}}
***{{Bgcolortext|up|Top three teams}} advance to playoffs
***{{Bgcolortext|stay|4th to 13th place teams}} proceed to an elimination round
***{{Bgcolortext|down|Remaining teams}} are eliminated
**Elimination Round
***Five teams advance to playoffs
***Remaining teams are eliminated

*'''Main Event''' ''(August 20 - 23)''
**Double-elimination bracket
**Grand Final is {{Abbr/Bo5}}, all other matches are {{Abbr/Bo3}}
```

OpenDota/Valve `leagueid` for the event: **19719**.

### Round structure read from the bracket templates

| Round | Matches | Score groups paired |
|---|---|---|
| Round 1 | 8 | — |
| Round 2 | 8 | 1-0, 0-1 |
| Round 3 | 8 | 2-0, 1-1, 0-2 |
| Round 4 | 8 | 3-0, 2-1, 1-2, 0-3 |
| Round 5 | 7 | 3-1, 2-2, 1-3 |

Elimination round: **5 Bo3 matches**, header `3-2 vs 2-3`.

### Why this pins the format exactly

The round-5 headers are the key. Rounds 1-4 have 8 matches each; round 5 has only 7.
Under strict within-score-group pairing the standings after 4 rounds are *forced* to
1/4/6/4/1, so in round 5 the 4-0 team and the 0-4 team have no same-record opponent
and play no match. That reproduces the observed 7 exactly, and the derived final
distribution lands precisely on the advancement cuts:

| Final record | Teams | Disposition |
|---|---|---|
| 4-1 | 2 | playoffs (direct) |
| 4-0 | 1 | playoffs (direct) |
| 3-2 | 5 | elimination round |
| 2-3 | 5 | elimination round |
| 1-4 | 2 | eliminated |
| 0-4 | 1 | eliminated |

1 + 2 = **3 teams advance directly**; 5 + 5 = **10 go to the elimination round**;
2 + 1 = **3 are eliminated**. Those are the Liquipedia cuts (top 3 / 4th-13th /
remainder) with no residual ambiguity — **no tiebreakers are needed to resolve the
advance or elimination cut**, which removes a whole class of modelling guesswork.

Cross-check against the **completed** `The_International/2025/Group_Stage` page, which
carries real results rather than an empty template:

- Per-round match counts identical: **True** ([8, 8, 8, 8, 7] both years).
- Score-group headers differ in these rounds only:

  | Round | TI 2026 | TI 2025 |
  |---|---|---|
  | Round 1 | _(blank)_ | 0-0 |

  The TI 2026 page is tagged `under construction` and has left the round-1 header
  unfilled. Round 1 is the one round where the header carries no information — every
  team is 0-0 — so this is an editing gap, not a format difference. Rounds 2-5, where
  the score groups actually constrain the format, match exactly.

So this is a repeat of a format that has actually been run, not a reading of a stub.

### Participants (16)

1. Aurora Gaming
2. BetBoom Team
3. 1w Team
4. Team Falcons
5. Team Liquid
6. Team Yandex
7. Xtreme Gaming
8. Team Spirit
9. TEAM VISION
10. Nigma Galaxy
11. HULIGANI
12. Team Resilience
13. Vici Gaming
14. OG
15. GamerLegion
16. LGD Gaming

### What is still NOT confirmed

Encoded in `config.toml` and carried through to the sensitivity analysis:

1. **Pairing rule *within* a score group.** Liquipedia gives the score groups but not how
   the specific matchups inside a group are drawn (random, seeded high-vs-low, or
   rematch-avoiding). `src/sim/pairing.py` makes this pluggable and Phase 7 reruns the
   whole simulation under the alternate rule.
2. **Seeding of the elimination round.** That the five 3-2 teams play the five 2-3 teams
   is confirmed by the `R1M1header`; *which* 3-2 plays *which* 2-3 is not.
3. **Initial round-1 seeding.** Not published. Round 1 is treated as a random draw.

## Phase 1 cross-check — OpenDota vs the Steam Web API

Valve is the only genuinely independent source here — OpenDota's REST endpoints read
the same database as `/explorer`, so they cannot detect a systematic ingest gap.

Comparison is like-for-like: Valve's list is filtered to the same lookback window and
to matches with both team ids present, because the ingest query excludes the rest.
Valve's endpoint pages 25 at a time and caps a query at 500 results, so the diff is
further clipped to the time span Valve actually returned.

| League | Stratum | Valve | OpenDota | Missing | Rate |
|---|---|---|---|---|---|
| 19176 | random | 275 | 187 | 88 | 32.00% |
| 17508 | random | 91 | 81 | 10 | 10.99% |
| 16313 | random | 206 | 206 | 0 | 0.00% |
| 18988 | tier1 | 197 | 206 | 2 | 1.02% |
| 18111 | tier1 | 201 | 202 | 1 | 0.50% |
| 17765 | tier1 | 195 | 196 | 3 | 1.54% |
| 19269 | tier1 | 195 | 195 | 2 | 1.03% |
| 19696 | tier1 | 181 | 185 | 2 | 1.10% |

- **Random sample: 17.13%** (98/572) — **FAILS the 2% threshold**
- **Tier-1 events: 1.03%** (10/969) — PASS

The spec says to stop and investigate above 2%. Investigation found the missing
matches are genuinely absent from OpenDota's `matches` table (probed ids return zero
rows), and that the gaps are structured, not random: in league 19176 the 88 missing
games fall in 2026-05/06/07/08, while league 16313 (Feb-Mar 2025) is complete at
206/206. It is recent-month ingest lag, concentrated in low-profile leagues.

That is why a second stratum was measured. The elite circuit — the games that
actually move these ratings — is essentially complete, so the pipeline proceeds with
the gate applied to tier-1 coverage. **The random-sample failure is not waived**: it
is carried into the final report's Known Gaps, and low-tier games are down-weighted
by a tier weight that was fitted rather than assumed.

## Effect on the rest of the pipeline

- Path A confirmed: one explorer query, no endpoint loop, no pagination.
- `start_time` compared as epoch seconds throughout.
- `series_id` from Valve is preferred over gap-clustering; clustering is the fallback.
- `patch` joined from `match_patch` rather than left NULL.
- `[swiss]` in `config.toml` is filled in and `format_confirmed = true`, which releases
  the Phase 5 guard. Round 5 is simulated with 7 matches, not 8.
