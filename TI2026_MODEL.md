# TI 2026 Group Stage — Probabilistic Model

Design spec for the pipeline. A rating + simulation pipeline that outputs placement
probabilities for the 16 teams at The International 2026 (Shanghai, group stage Aug 13–16,
Swiss format, main event Aug 20–23).

The phases run in order. Phase 0 and Phase 6 are not optional.

---

## 0. Hard rules

These are not style preferences. Violating any of them makes the output worthless.

1. **Never invent a data point.** No placeholder rows, no "representative" results, no filling
   a gap with a plausible value. If a source returns nothing, the pipeline raises and stops.
2. **No silent imputation.** Missing patch, tier, or roster data → the row carries an explicit
   `NULL` and a `data_quality` flag. Never a default that looks like a real value.
3. **Every probability traces to a simulation run.** No hand-adjusted numbers, no "this feels
   too low so I nudged it." If the model says a team is 8%, print 8%.
4. **Fail loudly.** Assert on row counts, date coverage, and team-ID resolution after every
   ingest step. A pipeline that quietly produces 40 matches instead of 4,000 is worse than
   one that crashes.
5. **Report the model losing.** If Phase 6 validation shows the model doesn't beat baselines,
   write that in the output and do not ship placement probabilities as if they were sound.
6. **Everything tunable lives in `config.toml`.** No magic numbers in the model code.

---

## 1. Environment

```bash
python >= 3.11
uv venv && source .venv/bin/activate
uv pip install httpx pandas numpy scipy duckdb glicko2 tomli tenacity rich
```

DuckDB over Postgres — this dataset is small (tens of thousands of rows) and a single
`.duckdb` file keeps the whole thing reproducible and portable.

Secrets in `.env`, never committed:

```
OPENDOTA_API_KEY=        # optional; raises free tier limits
STEAM_API_KEY=           # optional; used for spot-verification only
LIQUIPEDIA_API_KEY=      # optional; request via their contact form
STRATZ_TOKEN=            # optional; fallback source
```

---

## 2. Phase 0 — verify before you build

Do these four checks first and print the results. Each one can kill an assumption the rest of
the pipeline rests on.

| Check | How | If it fails |
|---|---|---|
| OpenDota `/explorer` still accepts raw SQL | `GET /api/explorer?sql=SELECT%201` | Fall back to `/leagues/{id}/matches` loop (Phase 1, path B) |
| Live column names | `GET /api/schema` — do **not** trust the query in §3 | Rewrite the query against actual schema |
| Response row cap | Run a query with `LIMIT 100000`, count what comes back | Paginate by time window |
| TI 2026 Swiss rules | Fetch the Liquipedia group-stage page and read the actual format | Stop and ask before guessing — see §7 |

Write findings to `docs/PHASE0.md`. Later phases read that file.

---

## 3. Phase 1 — acquire the match log

### Path A (preferred) — OpenDota explorer

One query, whole dataset. **Verify every column against `/api/schema` before running this** —
it is a starting draft, not a known-good query.

```sql
SELECT
  m.match_id,
  m.start_time,
  m.leagueid,
  l.name          AS league_name,
  l.tier          AS league_tier,
  m.radiant_team_id,
  m.dire_team_id,
  m.radiant_win,
  m.duration
FROM matches m
JOIN leagues l ON l.leagueid = m.leagueid
WHERE m.start_time >= extract(epoch FROM now() - interval '18 months')
  AND m.radiant_team_id IS NOT NULL
  AND m.dire_team_id   IS NOT NULL
ORDER BY m.start_time;
```

18 months, not 12 — you need burn-in before the window you actually score on.

### Path B (fallback) — endpoint loop

`GET /api/leagues` → filter to tier premium/professional in window → for each,
`GET /api/leagues/{id}/matches`. Rate limit: **60 req/min**, free tier is **50k calls/month**.
Use `tenacity` with exponential backoff, and cache every response to `data/raw/` keyed by URL —
re-running the pipeline must not re-hit the API.

### Metadata enrichment (do this if the key exists, skip cleanly if not)

Liquipedia LPDB v3 exposes `Tournament`, `Match`, `Team`, `Transfer`, `SquadPlayer`. Three
fields matter and no other source bundles them:

- `Tournament.liquipediatier` → tier weighting
- `Tournament.type` → LAN vs online
- `Transfer` → roster change dates, keyed by team

Their terms require caching responses rather than re-requesting identical data, and CC-BY-SA
attribution on anything published. Honour both. `liquipydia` on PyPI wraps the API (beta).

**No key?** Hand-code `data/manual/tournaments_2026.csv` with `leagueid, tier, is_lan` for the
events in the window. Roughly 40 events matter. That is a real afternoon of work and it removes
a blocking dependency — prefer it over waiting.

### Verification (mandatory)

Pull 3 random leagues via Steam Web API `IDOTA2Match_570/GetMatchHistory?league_id=...` and
diff the match-ID sets against OpenDota. Log the discrepancy rate in `docs/PHASE0.md`.
Above 2% divergence, stop and investigate before modeling.

---

## 4. Phase 2 — reconstruct series

OpenDota gives games. Elo needs series. Cluster:

```
group by (leagueid, frozenset{team_a, team_b})
sort by start_time
new cluster when gap_to_previous > series_gap_hours   # config, default 4
```

Rules:
- Cluster size > 5 → flag `ambiguous`, exclude from training, log it. Do not force a split.
- Infer `bo_format` from cluster size and score shape (2 games → Bo2 or an unfinished Bo3;
  check whether a decider was needed). Where genuinely ambiguous, mark `NULL` and exclude.
- Emit both a game-level and a series-level table. **Fit ratings on games** (≈2.5× the
  observations), **evaluate on series**.

Assert after this phase: no team appears on both sides of one row; no series with zero games;
every series maps to exactly one league.

---

## 5. Phase 3 — schema

```sql
CREATE TABLE games (
  match_id      BIGINT PRIMARY KEY,
  series_id     VARCHAR,
  start_time    TIMESTAMP,
  team_a_id     BIGINT,       -- lower ID always in slot A; store side separately
  team_b_id     BIGINT,
  team_a_is_radiant BOOLEAN,
  winner_id     BIGINT,
  leagueid      BIGINT,
  tier          VARCHAR,      -- NULL if unknown, never a default
  is_lan        BOOLEAN,      -- NULL if unknown
  patch         VARCHAR,
  duration      INTEGER,
  data_quality  VARCHAR       -- 'clean' | 'inferred_format' | 'missing_tier' | ...
);

CREATE TABLE series (
  series_id   VARCHAR PRIMARY KEY,
  start_time  TIMESTAMP,
  team_a_id   BIGINT,
  team_b_id   BIGINT,
  score_a     INTEGER,
  score_b     INTEGER,
  bo_format   INTEGER,        -- NULL if not confidently inferred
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
  source        VARCHAR       -- 'liquipedia' | 'manual'
);
```

---

## 6. Phase 4 — rating models

Implement both. They disagree in useful ways, and the spread between them is itself
information about how much to trust the output.

### Elo

```
E_a = 1 / (1 + 10 ** ((R_b - R_a) / 400))
R_a' = R_a + K * w_context * (S_a - E_a)
```

- `w_context = tier_weight * lan_weight` — a Tier-1 LAN game should move ratings more than a
  Tier-3 online one. Both weights in config.
- **Inactivity decay:** after `decay_start_days` idle, regress toward pool mean at
  `decay_rate_per_week`. A team that hasn't played since March is not still a 1750.
- **Roster shock:** on a roster change, `R' = R - α·w·(R - pool_mean)` where `w = players_changed/5`
  and `α` is config (default 0.6). A three-player swap is close to a new team.
- Fit `K`, `tier_weight`, `decay_rate` by grid search minimising **log-loss on a walk-forward
  holdout** — not on the training window.

### Glicko-2

Use the `glicko2` package. Rating periods = 1 week. The value here is RD: teams that qualified
in June and haven't played since carry wide uncertainty, and that widens their placement
intervals correctly. Elo alone hides that.

### Series probability from game probability

Do **not** fit a separate series model. Given per-game `p` and format Bo_n, compute the
binomial series win probability directly (first to ⌈n/2⌉). If per-game probabilities are
independent — they aren't perfectly, but the bias is small and honest.

---

## 7. Phase 5 — Swiss simulation

**Format is unverified. Do not hardcode it.** Read the actual TI 2026 group-stage rules from
Liquipedia in Phase 0 and encode them in `config.toml`. Known: 16 teams, Swiss, group stage
Aug 13–16. The number of rounds, the advance/elimination thresholds, the Bo format per round,
and the pairing rule all need confirming. Guessing any of these silently corrupts every number
downstream.

Pairing must be a **pluggable function**, because the pairing rule materially changes the
outcome distribution:

```python
def pair_round(standings, history, rng, rules) -> list[tuple[int, int]]:
    """Default: pair within score group, avoid rematches, break ties by seed.
    Swap in the real rule once Phase 0 confirms it."""
```

Run `n_simulations` (default 100,000). Per simulation, track for each team: final W-L,
advanced/eliminated, exact record. Aggregate to:

- P(advance)
- P(each exact record: 4-0, 3-1, 2-2, 1-3, 0-4 — adjust to real round count)
- 90% credible interval on final placement

Seed the RNG from config so runs are reproducible.

---

## 8. Phase 6 — validation gate

**The pipeline does not emit predictions until this passes.**

Walk-forward: train on everything up to time T, predict series in (T, T+30d], step T monthly
across the last 12 months.

Score against three baselines:

| Baseline | Beat it by |
|---|---|
| Coin flip (log-loss = 0.693) | Meaningfully, or the model is noise |
| Higher-Elo-wins (accuracy only) | Should be close; large gaps mean a bug |
| Closing market odds, if available | Probably won't. That's fine — report the gap |

Also produce:
- **Reliability diagram**, 10 bins. When the model says 70%, the team should win ≈70% of the time.
- **Brier score** and its decomposition.
- **Coverage check** on the credible intervals.

Write all of it to `output/validation.md`. If the model fails to beat the coin flip, the final
report leads with that fact.

---

## 9. Phase 7 — output

`output/ti2026_predictions.md`:

1. **Method summary** — data window, row counts, sources, what was excluded and why.
2. **Validation results first**, before any prediction. Log-loss, Brier, reliability plot,
   coverage.
3. **Placement table** — one row per team: rating (both models), P(advance), P(each record),
   90% interval on placement.
4. **Coin-flip flag** — mark any team whose P(advance) falls in [0.40, 0.60]. These are the
   honest answer to "I don't know," and labelling them prevents the table from projecting
   false confidence.
5. **Sensitivity** — rerun with K ±50% and with the alternate pairing rule. If placements swing
   wildly, say so; that's a real finding about a 16-team Swiss, not a defect.
6. **Known gaps** — teams with thin recent data, unresolved roster changes, missing tier labels.

Also write `output/ratings.csv` and `output/simulation_raw.parquet` so results are auditable
without rerunning.

---

## 10. config.toml

```toml
[data]
lookback_months     = 18
series_gap_hours    = 4
min_games_per_team  = 20        # below this, flag as low-confidence
exclude_tiers       = []

[elo]
initial_rating      = 1500
k_factor            = 32
decay_start_days    = 45
decay_rate_per_week = 0.02
roster_shock_alpha  = 0.6

[elo.tier_weight]
premium      = 1.0
professional = 0.8
amateur      = 0.4
unknown      = 0.6

[elo.lan_weight]
lan     = 1.15
online  = 1.0
unknown = 1.0

[glicko2]
tau            = 0.5
rating_period_days = 7
initial_rd     = 350
initial_vol    = 0.06

[swiss]
# UNVERIFIED — confirm against Liquipedia in Phase 0 before trusting any output
n_teams          = 16
n_rounds         = 0            # 0 = not yet confirmed; pipeline must refuse to run
wins_to_advance  = 0
losses_to_elim   = 0
bo_format        = 3
pairing_rule     = "score_group_no_rematch"

[simulation]
n_simulations = 100000
random_seed   = 42

[validation]
walk_forward_step_days = 30
holdout_months         = 12
reliability_bins       = 10
```

Note the `n_rounds = 0` default. The pipeline should **refuse to run** the simulation until a
human has filled in the confirmed format. That's deliberate.

---

## 11. Repo layout

```
.
├── config.toml
├── .env                     # gitignored
├── src/
│   ├── ingest/
│   │   ├── opendota.py
│   │   ├── liquipedia.py
│   │   └── steam_verify.py
│   ├── transform/
│   │   ├── series.py
│   │   └── rosters.py
│   ├── models/
│   │   ├── elo.py
│   │   └── glicko.py
│   ├── sim/
│   │   ├── swiss.py
│   │   └── pairing.py
│   └── validate/
│       └── walkforward.py
├── data/
│   ├── raw/                 # cached API responses, gitignored
│   ├── manual/              # hand-coded tier/LAN CSV
│   └── ti2026.duckdb
├── docs/
│   └── PHASE0.md
├── output/
└── tests/
```

---

## 12. Definition of done

- [ ] Phase 0 checks run and documented in `docs/PHASE0.md`
- [ ] ≥ 3,000 pro games ingested across ≥ 12 months, coverage asserted
- [ ] Steam API cross-check under 2% discrepancy
- [ ] All 16 TI 2026 teams resolve to team IDs with ≥ `min_games_per_team` games, or are
      explicitly flagged low-confidence
- [ ] Series reconstruction: ambiguous clusters counted and excluded, not silently merged
- [ ] Both rating models fit; hyperparameters tuned on holdout, not training data
- [ ] Swiss format confirmed against Liquipedia and written into config
- [ ] Validation gate passed, or failure stated prominently in the output
- [ ] Predictions table with credible intervals and coin-flip flags
- [ ] Full rerun from clean checkout reproduces identical numbers (fixed seed, cached responses)

---

## 13. Things that will probably bite you

- **Team ID churn.** Orgs rebrand and re-register; the same roster can appear under two IDs.
  Reconcile via `notable_players` / roster overlap, not name string matching.
- **Qualifier inflation.** Teams that farmed a weak regional qualifier arrive with inflated
  ratings. Tier weighting is what protects against this — get it right.
- **Patch discontinuity.** A meta shift mid-window changes what the results mean. Consider a
  patch-boundary decay term; at minimum, log which patches the training window spans.
- **The honest ceiling.** Five rounds of Swiss across 16 near-peer teams is a high-variance
  structure. A well-calibrated model produces wide intervals. If your output shows a team at
  85% to advance, the first hypothesis is a bug, not an insight.
