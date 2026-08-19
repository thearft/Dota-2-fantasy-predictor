# CLAUDE.md — TI 2026 prediction & fantasy pipeline

Context for Claude Code working in this repo. Read fully before editing.
`README.md` describes what the project does and what it scored; this file is about
how to work in it without breaking the thing that makes it worth anything.

Published at **github.com/thearft/Dota-2-fantasy-predictor** (public, `main`).

## What this is

A rating + simulation pipeline for The International 2026. It rebuilds the pro Dota 2 match
record from public sources, fits Elo and Glicko-2, simulates the Swiss group stage and the
double-elimination main event, and produces four deliverables: placement probabilities, a
fantasy banner lineup + coach title, a filled 14-series predictions bracket, and the
validation that says whether any of it beats a coin flip.

No agent framework. Plain Python modules run by hand as `python -m src.<module>`, in order.
DuckDB (`data/ti2026.duckdb`) is the store — small dataset, single portable file.

## Golden rules (do not violate)

These come from `TI2026_MODEL.md` §0 and are the whole reason the output is trustworthy.
Breaking one silently is worse than crashing.

1. **Never invent a data point.** No placeholder rows, no "representative" results, no
   plausible value filling a gap. Source returns nothing → the pipeline raises and stops.
2. **No silent imputation.** Missing patch, tier or roster data carries an explicit `NULL`
   plus a `data_quality` flag. Never a default that reads like a real value.
3. **Every probability traces to a seeded simulation run.** No hand-adjusted numbers. If
   the model says 8%, print 8%.
4. **Fail loudly.** Assert row counts, date coverage and team-ID resolution after every
   ingest step. Quietly producing 40 matches instead of 4,000 is worse than crashing.
5. **Report the model losing.** If validation does not beat the baselines, that leads the
   output and the probabilities do not ship as sound.
6. **No magic numbers in model code.** Everything tunable lives in `config.toml`.

Two more that are specific to how this repo has been worked on:

7. **Never edit `output/group_stage_archive/`.** That is the 2026-08-04 prediction, frozen
   before a game was played. It is the only reason the 14/16 validation claim is checkable.
   Regenerating it destroys the evidence.
8. **Do not re-tune after seeing a result.** The walk-forward folds are split tuning (6) /
   validation (7) and disjoint on purpose. Glicko-2 stays the headline model because the
   pre-registered gate chose it — even though Elo edged it on the 44-series sample.

## Run order

Order matters — identity reconciliation must precede team resolution, or teams resolve to
the wrong `team_id` and everything downstream is quietly wrong.

```
phase0 → ingest.opendota → ingest.liquipedia → ingest.steam_verify
       → transform.series → transform.identity → ingest.teams
       → validate.walkforward → report → fantasy

then, once the group stage has been played:
ingest.groupstage → score_groupstage → main_event
       → main_event_bracket → main_event_fantasy → main_event_titles
```

Reproducibility: every HTTP response caches under `data/raw/`, the window is pinned to
`[data].as_of_date` in `config.toml`, and the RNG is seeded from config. A clean rerun
reproduces the same numbers — if it does not, something is wrong, do not paper over it.

## Established facts — do not re-derive or assume otherwise

These were established against primary sources and cost real effort. `docs/PHASE0.md`
(pre-event) and `docs/MAIN_EVENT.md` (post-group-stage) carry the evidence.

- **The TI 2026 Swiss format is fully determined and needs no tiebreakers.** Round 5 has
  seven matches, not eight. Confirmed by the played event: round shape `[8,8,8,8,7]+5`,
  final records `4-0:1, 4-1:2, 3-2:5, 2-3:5, 1-4:2, 0-4:1`.
- **OpenDota's `leagues.tier` is unusable** in this era. Tier comes from Liquipedia, with
  qualifiers weighted separately from their parent tier.
- **Team-ID churn is pervasive, not exceptional.** Most TI rosters played under 2–4
  `team_id`s in the window. Identity is reconciled by roster overlap, not by name.
- **OpenDota has real coverage gaps** — 17% of Valve's matches missing in a random league
  sample, but only ~1% on tier-1 events.
- **Fantasy: watchers and lotuses are exposed by no public API.** They are reported missing
  and excluded from scoring. Never impute them (rule 2). Hero-colour tags for the title
  *prefix* live in the client's `npc_heroes.txt` and are likewise unavailable.
- **The fantasy scoring rule is quoted from the in-client glossary**, not inferred: role
  players averaged per game, two best games of a series summed, **best series of the period
  only**. That last clause is why title suffixes are bootstrapped through the real pipeline
  rather than priced as `bonus × P(condition)`.

## Secrets

`.env` is gitignored and every key in it is optional — the pipeline runs without any.
`STEAM_API_KEY` enables the cross-check. Never print, commit or move these.

## Working style here

- The repo is public. Anything committed is public — check before adding data files.
- `data/raw/` (71 MB HTTP cache), `data/ti2026.duckdb` and `output/*.parquet` are generated
  and gitignored. Do not commit them; the pipeline rebuilds them.
- `output/` **is** committed — the predictions are the deliverable. Reruns will show as
  diffs on results files; that is expected.
- Tests are `pytest tests/ -q` — `test_models.py` and `test_swiss.py`. The Swiss tests
  encode the format derivation; if one fails, the format reading changed, which is a big
  deal and not a test to relax.
- The docstrings in `src/main_event*.py` and `src/score_groupstage.py` carry the reasoning
  behind each module. Read the docstring before changing a module's behaviour.
