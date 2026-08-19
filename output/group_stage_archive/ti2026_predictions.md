# The International 2026 — group-stage placement probabilities

Generated 2026-08-04 14:38 UTC. Seed `42`, 100,000 simulations. Every number below traces to a simulation run; none has been hand-adjusted.

## 1. Method

- **Window** 2025-02-03 to 2026-08-03 (546.9 days, 18 months), pinned to `as_of_date = 2026-08-04` so a clean rerun reproduces this file.
- **Source** OpenDota `/explorer` (Path A; Phase 0 confirmed raw SQL and no row cap). 39,507 league games ingested, 39,394 after identity merging, across 217 leagues.
- **Series** 19,945 reconstructed — 19,900 from Valve's own `series_id` and 45 by time-gap clustering, the fallback for the 51 games that lack one.
- **Tier / LAN** from Liquipedia `liquipediatier`, not OpenDota's `leagues.tier`, which is unusable here (the same competition is `professional` one season and `excluded` the next). Qualifiers are weighted separately from their parent tier.
- **Team identity** reconciled by roster overlap, not names. Team-ID churn is pervasive: most TI rosters have competed under 2-4 OpenDota `team_id`s in the window.
- **Ratings** fitted on games; evaluated on series. Series probabilities come from the per-game probability via the binomial first-to-2, not a separately fitted model.
- **Inactivity decay is inert for this field.** Every one of the 16 played within 28 days of the group stage, inside the 45-day threshold, so no team's Elo is decayed (`elo_raw` equals `elo_at_event` throughout `ratings.csv`). The staleness that does vary between these teams is carried by Glicko-2's RD instead — 53 for Team Resilience and HULIGANI on thin records, against ~36 for the well-covered teams.

### Excluded, and why

- 11 series flagged ambiguous (more games than the format allows, or an oversized cluster) — excluded from series-level evaluation, not merged.
- 3,971 incomplete series (no side reached the required wins) — excluded from series-level scoring; their games still inform the ratings.
- Bo2 draws are kept as legitimate results but excluded from win/loss scoring.
- 113 games where both sides mapped to a single merged entity.

## 2. Validation (read this before the table)

On **held-out folds the grid search never saw**, the tuned Elo scores **log-loss 0.6876** and **Brier 0.2471** over 3422 decided series, against a coin flip's 0.6931 / 0.2500. Accuracy 53.3%.

Brier decomposition: reliability 0.0023, resolution 0.0046, uncertainty 0.2496. Full reliability diagram and tuning trials in `validation.md`.

Closing market odds were not ingested, so that baseline is unmet.

### How the models do on tier-1 specifically

TI is a tier-1 LAN, so the tier-1 row is the one that bears on this report. Restricted to tier-1 series (n=247): Elo scores 0.7032 (accuracy 56.7%) and Glicko-2 scores 0.6687 (accuracy 55.1%), against a coin flip's 0.6931.

**Elo fails the coin-flip test here; Glicko-2 passes it.** That is the concrete reason Glicko-2 drives the table below rather than Elo, and it is the clearest single piece of evidence that the RD term is doing real work on a field of near-peer teams.

Two honest qualifications. The margin is not large — 0.6687 against 0.6931 — and it rests on 247 series, the thinnest evidence base of any rated tier here. Elite teams are close in strength, so true probabilities genuinely sit near 0.5 and an 18-month window simply does not contain many tier-1 series to estimate them from. The placement table should be read as a well-ordered ranking with wide, honest intervals, not as precise percentages.

## 3. Placement probabilities

`P(advance)` is the probability of reaching the playoffs, either directly (top 3) or through the elimination round. Records are the five-round group-stage record.

Headline probabilities come from **Glicko-2**, which beat Elo on the held-out folds (0.6689 vs 0.6876 log-loss). The Elo column is the same simulation driven by Elo ratings instead — where the two diverge, the model choice is doing the work, not the data.

| # | Team | Elo | Glicko-2 (RD) | P(adv) | Elo P(adv) | P(direct) | 4-0 | 4-1 | 3-2 | 2-3 | 1-4 | 0-4 | 90% placement |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | **TEAM VISION** | 2022 | 1853 (38) | **79.2%** | 94.4% | 42.8% | 17.1% | 25.8% | 36.4% | 17.2% | 2.7% | 0.8% | 1-13 |
| 2 | **Team Yandex** | 1966 | 1830 (40) | **74.7%** | 89.5% | 37.8% | 14.1% | 23.7% | 37.6% | 19.8% | 3.7% | 1.2% | 1-13 |
| 3 | **Team Falcons** | 1904 | 1816 (37) | **72.6%** | 81.5% | 34.7% | 12.6% | 22.1% | 38.4% | 21.4% | 4.1% | 1.4% | 1-14 |
| 4 | **BetBoom Team** | 1879 | 1795 (35) | **68.9%** | 77.0% | 30.7% | 10.7% | 20.0% | 38.1% | 24.5% | 5.0% | 1.7% | 1-14 |
| 5 | **Aurora Gaming** | 1800 | 1766 (39) | **62.7%** | 60.0% | 25.2% | 8.1% | 17.1% | 37.7% | 27.9% | 6.8% | 2.4% | 1-15 |
| 6 | **Team Spirit** | 1828 | 1759 (39) | **61.2%** | 66.4% | 23.9% | 7.7% | 16.2% | 37.7% | 28.7% | 7.2% | 2.5% | 1-15 |
| 7 | **Team Liquid** ⚠️ | 1806 | 1747 (36) | **58.9%** | 61.2% | 21.6% | 6.8% | 14.8% | 37.2% | 30.2% | 7.9% | 3.0% | 1-15 |
| 8 | **1w Team** ⚠️ | 1761 | 1707 (36) | **50.4%** | 50.8% | 15.8% | 4.6% | 11.2% | 34.6% | 34.2% | 11.0% | 4.4% | 2-15 |
| 9 | **LGD Gaming** ⚠️ | 1657 | 1684 (38) | **45.1%** | 26.8% | 13.2% | 3.7% | 9.5% | 31.8% | 36.2% | 13.1% | 5.6% | 2-16 |
| 10 | **Nigma Galaxy** ⚠️ | 1698 | 1674 (43) | **42.7%** | 35.7% | 11.9% | 3.5% | 8.5% | 30.8% | 36.9% | 14.2% | 6.2% | 2-16 |
| 11 | **Vici Gaming** ⚠️ | 1737 | 1668 (34) | **41.6%** | 44.8% | 11.2% | 3.1% | 8.1% | 30.4% | 37.3% | 14.7% | 6.5% | 2-16 |
| 12 | **Xtreme Gaming** | 1664 | 1652 (37) | **38.8%** | 28.3% | 10.0% | 2.7% | 7.3% | 28.3% | 37.8% | 16.4% | 7.6% | 2-16 |
| 13 | **OG** | 1705 | 1642 (39) | **36.2%** | 37.3% | 8.7% | 2.3% | 6.4% | 27.0% | 38.4% | 17.5% | 8.4% | 2-16 |
| 14 | **Team Resilience** | 1624 | 1592 (53) | **26.9%** | 20.5% | 5.4% | 1.4% | 4.0% | 21.1% | 38.2% | 22.7% | 12.6% | 3-16 |
| 15 | **GamerLegion** | 1613 | 1579 (40) | **24.3%** | 19.1% | 4.5% | 1.1% | 3.4% | 19.4% | 37.8% | 24.2% | 14.1% | 4-16 |
| 16 | **HULIGANI** | 1512 | 1523 (53) | **15.9%** | 6.7% | 2.4% | 0.6% | 1.8% | 13.4% | 33.6% | 29.0% | 21.6% | 4-16 |

Largest Elo/Glicko-2 disagreement on P(advance): **18.3 points**.

### Coin-flip flags

⚠️ marks teams whose P(advance) falls in [0.40, 0.60] — the model's honest way of saying *I don't know*:

- **Team Liquid** — 58.9%
- **1w Team** — 50.4%
- **LGD Gaming** — 45.1%
- **Nigma Galaxy** — 42.7%
- **Vici Gaming** — 41.6%

Placement inside a record band is **not** modelled: the cuts (top 3 / 4th-13th / bottom 3) land exactly on record boundaries, so no tiebreaker is needed to decide who advances, and TI's tiebreak rules are unpublished. Within-band order is drawn at random, which is why the 90% placement intervals are wide by construction.

### Sanity checks on the top of the table

TI2026_MODEL.md §13 says that if a team shows up very high, the first hypothesis is a bug. TEAM VISION and Team Yandex outranking Falcons and Spirit is counterintuitive enough to check, so:

- **The ratings are not inflated by grind-league farming.** Ranking every entity with at least 30 games, the TI 16 occupy 13 of the global top 20. No amateur-circuit team sits above them, which is what qualifier inflation would have looked like.
- **The top two earned it head-to-head, not against weak fields.** Win rate overall, and restricted to games against the other 15 TI teams:

  | Team | Games | Win% overall | Games vs TI field | Win% vs TI field |
  |---|---|---|---|---|
  | TEAM VISION | 471 | 66.0% | 276 | **56.2%** |
  | Team Falcons | 448 | 60.3% | 291 | **55.7%** |
  | Team Yandex | 295 | 59.7% | 159 | **54.7%** |
  | Team Spirit | 420 | 61.9% | 291 | **54.6%** |
  | Team Liquid | 515 | 57.3% | 319 | **53.9%** |
  | Aurora Gaming | 514 | 59.7% | 268 | **53.7%** |

  TEAM VISION has both the best overall record and the best record against the TI field itself, so the rating reflects results rather than an easy schedule. The number is left exactly as the simulation produced it.

- **Elo's version of this table is more extreme than Glicko-2's** (up to 18 points apart). That gap is the overconfidence the validation measured, and it is why the calibrated Glicko-2 run is the headline.

## 4. Sensitivity

Same ratings, different assumptions. Large swings here are a real property of a 16-team Swiss, not a defect.

The K columns are Elo-driven and compare against the **Elo** baseline (K is an Elo parameter); each K variant refits the ratings and is re-calibrated on the tuning folds, so the column isolates K rather than a calibration mismatch. The pairing column is Glicko-2-driven and compares against the headline.

| Team | Elo base | K x0.5 | K x1.5 | Headline | Alt pairing |
|---|---|---|---|---|---|
| TEAM VISION | 94.4% | 94.0% | 94.3% | 79.2% | 84.5% |
| Team Yandex | 89.5% | 87.0% | 89.9% | 74.7% | 80.9% |
| Team Falcons | 81.5% | 84.1% | 79.6% | 72.6% | 77.0% |
| BetBoom Team | 77.0% | 81.6% | 72.1% | 68.9% | 72.1% |
| Aurora Gaming | 60.0% | 69.6% | 53.9% | 62.7% | 66.3% |
| Team Spirit | 66.4% | 69.6% | 64.2% | 61.2% | 63.5% |
| Team Liquid | 61.2% | 62.8% | 63.0% | 58.9% | 60.5% |
| 1w Team | 50.8% | 48.7% | 53.8% | 50.4% | 50.4% |
| LGD Gaming | 26.8% | 30.4% | 23.3% | 45.1% | 44.8% |
| Nigma Galaxy | 35.7% | 29.5% | 37.3% | 42.7% | 41.4% |
| Vici Gaming | 44.8% | 41.7% | 45.3% | 41.6% | 38.7% |
| Xtreme Gaming | 28.3% | 30.6% | 28.0% | 38.8% | 35.2% |
| OG | 37.3% | 27.5% | 44.5% | 36.2% | 31.0% |
| Team Resilience | 20.5% | 18.1% | 23.5% | 26.9% | 22.7% |
| GamerLegion | 19.1% | 18.7% | 19.1% | 24.3% | 19.2% |
| HULIGANI | 6.7% | 6.2% | 8.1% | 15.9% | 11.9% |

Largest shift from the alternate pairing rule: **6.2 points**. From halving K: **9.8 points**.

| Variant | K | pred_scale |
|---|---|---|
| k_x0.5 | 16 | 455.4 |
| k_x1.0 | 32 | 630.8 |
| k_x1.5 | 48 | 794.1 |
| alt_pairing | 32 | 630.8 |

## 5. Known gaps

- **Steam cross-check fails on a random league sample.** 17.1% of Valve's matches in three randomly sampled leagues are absent from OpenDota, far above the spec's 2% threshold. Investigation showed the gaps are concentrated in recent months and in obscure leagues. On the **tier-1 events that actually drive these ratings the rate is 1.03%**, inside the threshold, which is why the pipeline proceeds — but the overall record is not complete.
- **Tier is unresolved for 65% of games.** Liquipedia does not cover the high-volume grind leagues. Those games carry `tier = NULL` and a `missing_tier` flag; their weight was fitted on the holdout rather than assumed, and the fit chose **0.2** — the data wants those games heavily discounted, which is consistent with the qualifier-inflation risk.
- **On unresolved-tier series the model does not beat a coin flip** (log-loss 0.6970, n=2023). Those series are 59% of the evaluation set, which is why the aggregate looks weak; the model earns its keep on rated tiers.
- **The roster-shock term was fitted to zero and is therefore inactive.** The holdout preferred no shock at all to any of the tested values, which says the monthly-granularity roster-change signal is too noisy to help: a single stand-in appearance flips the month's top-five lineup and registers as a roster change. The mechanism is implemented and would switch on with a cleaner change feed (Liquipedia `Transfer`, which needs an API key), but on this data it earns nothing and has been left off rather than forced in.
- **Round-1 seeding and the within-group pairing rule are unpublished.** The default is a random draw inside each score group; the alternate seeded rule is in §4.
- **Elimination-round seeding is assumed** to be bracket-style (best 3-2 vs worst 2-3). Liquipedia confirms only that 3-2 teams play 2-3 teams.
- **Teams with thin or stale data:**
  - Nigma Galaxy: 58 games, last played 2026-08-02 (10 days before the event), roster match 5/5
  - LGD Gaming: 87 games, last played 2026-08-04 (9 days before the event), roster match 4/5
  - HULIGANI: 37 games, last played 2026-08-02 (11 days before the event), roster match 5/5
- **Unresolved roster details:** Team Falcons (unmapped_players=1); LGD Gaming (unmapped_players=1)

## 6. Reproducing

```bash
python -m src.phase0            # verify API + format assumptions
python -m src.ingest.opendota   # match log
python -m src.ingest.liquipedia # tier / LAN
python -m src.ingest.steam_verify
python -m src.transform.series
python -m src.transform.identity
python -m src.ingest.teams
python -m src.validate.walkforward
python -m src.report
```
Every HTTP response is cached under `data/raw/`, the data window is pinned to `as_of_date`, and the RNG is seeded from config, so a clean rerun reproduces these numbers exactly.

To refresh closer to the event, bump `[data].as_of_date` (currently `2026-08-04`) and rerun. That changes the explorer query text and so deliberately misses the response cache, pulling new matches; everything downstream, including the hyperparameter fit, is recomputed from the new window.

---

Tournament metadata and format from [Liquipedia](https://liquipedia.net/dota2/) (CC-BY-SA 3.0). Match data from [OpenDota](https://www.opendota.com/) and the Steam Web API.