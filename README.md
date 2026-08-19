# The International 2026 — prediction & fantasy pipeline

A rating and simulation pipeline for The International 2026 (Shanghai). It rebuilds the
professional Dota 2 match record from public sources, fits two rating models, simulates the
tournament, and turns the resulting distribution into the four things the event actually
asks you to submit:

| Output | Question it answers |
|---|---|
| **Placement probabilities** | How likely is each team to win, reach the grand final, finish top 3 |
| **Fantasy lineup** | Which team to put in each banner slot, and which coach title to wear |
| **Predictions bracket** | Which of the 16,384 legal brackets to submit, under a convex payoff |
| **Validation** | Whether any of the above beat a coin flip — measured, then reported either way |

Every number traces to a seeded simulation run. None is hand-adjusted.

---

## Does it work?

The group stage handed the project a clean out-of-sample test. Ratings were frozen and
published on **2026-08-04**, before a game was played. The event then produced **44 tier-1
Bo3 series between exactly the sixteen teams the model had rated**.

| Model (frozen 2026-08-04) | Log-loss | Brier | Accuracy |
|---|---|---|---|
| **Glicko-2** | 0.5935 | 0.2029 | **70.5%** (31/44) |
| **Elo** | **0.5768** | 0.1988 | 68.2% (30/44) |
| Coin flip | 0.6931 | 0.2500 | 50% |

The published `P(advance)` table went **14 of 16** — log-loss 0.3984 against a coin flip's
0.6931. Its only misses were Aurora Gaming (60% to advance, eliminated) and Nigma Galaxy
(36%, went 4-1).

Two honest notes, both of which the pipeline reports rather than buries. **Elo edged
Glicko-2 on this sample**, reversing the walk-forward result that made Glicko-2 the headline
model; on n=44 that is not decisive, so Glicko-2 stays as the pre-registered choice and Elo
is printed beside it. And every team's 90% placement interval in the main event runs **1st
to 7th** — which is what a 14-match double elimination between eight near-peer teams
genuinely looks like, not a defect to be tuned away.

## The format was derived before it was played

`src/phase0.py` establishes the tournament structure from primary sources rather than
assuming it. It found that TI 2026's Swiss stage is **fully determined and needs no
tiebreakers**: round 5 has seven matches, not eight, because strict within-score-group
pairing forces the standings after four rounds to 1/4/6/4/1, leaving the 4-0 and 0-4 teams
with no same-record opponent.

That predicted a round shape of `[8, 8, 8, 8, 7] + 5` and a final record distribution of
`4-0:1, 4-1:2, 3-2:5, 2-3:5, 1-4:2, 0-4:1`. When the group stage was ingested and rebuilt
afterwards, both came back **exactly right**, including the prediction that the 4-0 and 0-4
teams would play no fifth match. See `docs/PHASE0.md` and `docs/MAIN_EVENT.md`.

---

## Hard rules

These govern the pipeline; violating any of them makes the output worthless.

1. **Never invent a data point.** No placeholder rows, no "representative" results. If a
   source returns nothing, the pipeline raises and stops.
2. **No silent imputation.** Missing patch, tier, or roster data carries an explicit `NULL`
   and a `data_quality` flag — never a default that looks like a real value.
3. **Every probability traces to a simulation run.** If the model says 8%, it prints 8%.
4. **Fail loudly.** Row counts, date coverage and team-ID resolution are asserted after every
   ingest step. A pipeline that quietly produces 40 matches instead of 4,000 is worse than one
   that crashes.
5. **Report the model losing.** If validation shows it does not beat the baselines, that goes
   in the output and the placement probabilities do not ship as if they were sound.
6. **Everything tunable lives in `config.toml`.** No magic numbers in model code.

Reproducibility follows from the same discipline: every HTTP response is cached under
`data/raw/`, the data window is pinned to `[data].as_of_date`, and the RNG is seeded from
config — so a clean rerun reproduces the same numbers.

---

## Setup

```bash
uv venv --python 3.12 && source .venv/bin/activate
uv pip install httpx pandas numpy scipy duckdb glicko2 tomli tenacity rich pyarrow pytest
cp .env.example .env      # all keys optional; STEAM_API_KEY enables the cross-check
```

## Run

Order matters — identity reconciliation must precede team resolution.

```bash
# Group stage
python -m src.phase0             # verify API + format assumptions   -> docs/PHASE0.md
python -m src.ingest.opendota    # match log (one /explorer query)
python -m src.ingest.liquipedia  # tier / LAN per league (~7 min, cached)
python -m src.ingest.steam_verify
python -m src.transform.series   # games + series tables             -> data/ti2026.duckdb
python -m src.transform.identity # merge team_ids belonging to one roster
python -m src.ingest.teams       # resolve the 16 TI teams
python -m src.validate.walkforward   # tuning + validation gate      -> output/validation.json
python -m src.report             #                                   -> output/ti2026_predictions.md
python -m src.fantasy            #                                   -> output/fantasy_picks.md

# Main event (after the group stage has been played)
python -m src.ingest.groupstage      # rebuild + assert the played group stage
python -m src.score_groupstage       # score the frozen prediction    -> output/groupstage_scored.json
python -m src.main_event             # refreshed ratings + bracket sim
python -m src.main_event_bracket     # enumerate 16,384 brackets
python -m src.main_event_fantasy     # banner slots
python -m src.main_event_titles      # coach title, bootstrapped

pytest tests/ -q
```

---

## How the fantasy side works

Fantasy is a different objective from placement, but it reuses the same simulation: fantasy
points accrue **per game played**, and the Swiss/bracket simulation already says how many
matches each team is expected to play.

Three things drive the main-event picks, and none of them is a stat rate:

- **Only eight of sixteen teams still exist.** A slot filled with an eliminated team scores
  zero — a far larger effect than any per-game average.
- **The banner is the scoring function.** The main-event banner carries five emblems per
  slot, and only stats present on it score at all.
- **The scoring rule is quoted, not assumed.** Role players are averaged per game, the two
  best games of a series are summed, and **only the best series of the period counts**. That
  last step changes what a conditional title bonus is worth, in opposite directions: a bonus
  landing at random is worth *more* than its headline percent, because a boosted series is
  likelier to become the one that counts, while a bonus landing on a player's bad games is
  worth far *less*, because those games are dropped twice over. Every title suffix is
  therefore bootstrapped through the real scoring pipeline rather than priced as
  `bonus × P(condition)`.

Stat availability is checked against the API rather than assumed. `gold_per_min`,
`towers_killed`, `roshans_killed` and `firstblood_claimed` are real columns; smokes, courier
kills and madstone uses come from parsed JSON; **watchers and lotuses are exposed nowhere**,
so they are reported as missing and excluded from the score — never imputed. The title
*prefix* is likewise unmeasurable from public data (Valve's hero-colour tags live in the
client's `npc_heroes.txt`), so it falls back to third-party per-player frequencies, weighted
by each slot's projected share of points, and says so in the output.

## Why the bracket is not just "pick the favourite"

The compendium scores a **filled bracket** — a winner for each of the fourteen main-event
series, on a steeply escalating table (1 correct = 120, 7 = 3,360, 14 = 12,000).

A bracket must be **self-consistent**: you cannot pick a grand-final winner without also
advancing that team through every prior round, so the fourteen picks are one joint choice,
not fourteen independent ones. There are exactly 2¹⁴ = **16,384 legal brackets**, few enough
to enumerate exhaustively rather than search.

And because the payoff is **convex**, maximising expected *hits* and expected *points* are
different problems — a bracket that commits to one team's path has correlated outcomes and
so more upside for the same hit count. Both objectives are optimised and both are reported.
Expected hits is exact from the per-slot marginals; expected points needs the joint
distribution, which is why `src/sim/bracket.py` records the winner of every slot in every
simulated run.

---

## Layout

```
config.toml               all tunables; [swiss] holds the confirmed format
TI2026_MODEL.md           design spec — phases, hard rules, acceptance gates

src/phase0.py             verify API + tournament-format assumptions
src/ingest/               opendota, liquipedia, steam_verify, teams, groupstage
src/transform/            series reconstruction, team identity + roster changes
src/models/               elo, glicko
src/sim/                  swiss, bracket, pairing (pluggable)
src/validate/             walkforward tuning + validation gate
src/report.py             group-stage report
src/score_groupstage.py   score the frozen prediction against what happened
src/fantasy.py            group-stage fantasy picker
src/main_event*.py        main-event ratings, bracket, fantasy, titles

docs/PHASE0.md            pre-event verification findings
docs/MAIN_EVENT.md        post-group-stage verification findings
output/                   predictions, validation, ratings, fantasy, brackets
output/group_stage_archive/   the 2026-08-04 prediction, frozen for scoring
```

`data/raw/` (HTTP cache), `data/ti2026.duckdb` and `output/*.parquet` are generated and
gitignored — the pipeline rebuilds them.

---

## Data sources

Tournament metadata and format from [Liquipedia](https://liquipedia.net/dota2/), CC-BY-SA
3.0. Match data from [OpenDota](https://www.opendota.com/) and the Steam Web API.

A note on source quality, established rather than assumed: OpenDota's `leagues.tier` is
unusable in this era, so tier comes from Liquipedia with qualifiers weighted separately from
their parent tier. Team-ID churn is pervasive rather than exceptional — most TI rosters have
played under two to four `team_id`s in the data window — so identity is reconciled by roster
overlap. And OpenDota has real coverage gaps: 17% of Valve's matches were missing in a random
league sample, concentrated in recent months and low-profile leagues, though only ~1% on
tier-1 events.
