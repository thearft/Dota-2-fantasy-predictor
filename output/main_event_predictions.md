# The International 2026 — main event predictions

Generated 2026-08-16, seed `42`, 100,000 simulated brackets. Data window pinned to
`as_of_date = 2026-08-17`, so every one of the 44 group-stage series is inside the ratings.
Every number traces to `output/main_event_sim.json`, `output/main_event_fantasy.json`,
`output/main_event_titles.json` or `output/groupstage_scored.json`. None is hand-adjusted.

Evidence for the format, the bracket wiring and the fantasy ruleset: `docs/MAIN_EVENT.md`.

---

## 1. Validation first — how the frozen model actually did

The group stage handed this project the test it never had. The ratings published on
2026-08-04 were frozen before a game was played, and the event then produced **44 tier-1
Bo3 series between exactly these sixteen teams**. That is a far better evidence base than
the mixed-tier walk-forward folds, and it is scored in `src/score_groupstage.py`.

| Model (frozen 2026-08-04) | Log-loss | Brier | Accuracy |
|---|---|---|---|
| **Glicko-2** | **0.5935** | 0.2029 | **70.5%** (31/44) |
| **Elo** | **0.5768** | 0.1988 | 68.2% (30/44) |
| Coin flip | 0.6931 | 0.2500 | 50% |

Both beat the coin flip by a wide margin — much wider than the walk-forward gate had
suggested was likely. The published `P(advance)` table went **14 of 16**, log-loss 0.3984
against a coin flip's 0.6931. Its two misses were Aurora Gaming (60% to advance, went out
in the elimination round) and Nigma Galaxy (36%, went 4-1).

One honest note: **Elo edged Glicko-2 here**, reversing the walk-forward result that made
Glicko-2 the headline model. On n=44 that is not decisive, and the headline below stays on
Glicko-2 because that is what the pre-registered gate chose — but the Elo column is
reported alongside it rather than buried.

The refreshed walk-forward gate also passes, and is stronger than before on the tier that
matters: restricted to tier-1 series (n=291), Glicko-2 scores **0.6420 log-loss at 62.9%
accuracy**, against 0.6687 at 55.1% on the pre-event run.

---

## 2. The bracket

All eight qualifiers start in the **upper** bracket. Grand Final Bo5, everything else Bo3.
The quarterfinal draw is published; the lower-bracket wiring was recovered from the
completed 2025 bracket (see `docs/MAIN_EVENT.md` §3).

### Placement probabilities

Headline is Glicko-2, temperature-calibrated on held-out folds.

| Team | Glicko-2 (RD) | Champion | Grand final | Top 3 | 5th-6th | 7th-8th | E[matches] |
|---|---|---|---|---|---|---|---|
| **TEAM VISION** | 1879 (37) | **25.8%** | 41.6% | 54.4% | 19.1% | 15.1% | 3.87 |
| **Team Falcons** | 1800 (33) | **14.0%** | 28.4% | 42.2% | 24.5% | 21.1% | 3.60 |
| **Team Yandex** | 1804 (36) | **13.6%** | 27.5% | 40.7% | 24.6% | 22.0% | 3.58 |
| **Team Liquid** | 1790 (33) | **11.8%** | 24.8% | 37.7% | 25.7% | 23.9% | 3.52 |
| **BetBoom Team** | 1783 (32) | **10.4%** | 21.4% | 33.1% | 25.0% | 28.7% | 3.41 |
| **Team Spirit** | 1768 (36) | **9.6%** | 21.1% | 33.6% | 26.2% | 27.3% | 3.42 |
| **1w Team** | 1756 (32) | **8.7%** | 19.5% | 31.4% | 26.9% | 28.9% | 3.37 |
| **Nigma Galaxy** | 1728 (41) | **6.1%** | 15.7% | 27.1% | 28.0% | 32.9% | 3.24 |

Every team's 90% placement interval is **1st to 7th**. That is not a defect — it is what a
14-match double elimination between eight near-peer teams actually looks like. Read the
table as a ranking with real but modest separation, not as precise forecasts.

### Round one, and the single-most-likely path

| Match | Model |
|---|---|
| 1w Team vs **Team Spirit** | 51% / 49% — a coin flip |
| **TEAM VISION** vs BetBoom Team | **60%** / 40% |
| Team Liquid vs **Team Yandex** | 52% / 48% — a coin flip |
| Nigma Galaxy vs **Team Falcons** | 42% / **58%** |

Chaining the modal winner at each step gives **TEAM VISION over Team Falcons in the grand
final**, but that exact path occurs in only **9%** of simulations, and TEAM VISION wins the
event in 25.8%. Treat the path as illustrative and the probabilities as the real output.

### Sensitivity

| Team | Headline (Glicko-2) | Elo | Recent form (90 days) |
|---|---|---|---|
| TEAM VISION | 25.8% | 46.1% | 39.0% |
| Team Falcons | 14.0% | 9.4% | 8.6% |
| Team Yandex | 13.6% | 8.8% | 14.0% |
| Team Liquid | 11.8% | 13.8% | 8.8% |
| BetBoom Team | 10.4% | 6.0% | 8.2% |
| Team Spirit | 9.6% | 5.8% | 6.8% |
| 1w Team | 8.7% | 6.9% | 7.6% |
| Nigma Galaxy | 6.1% | 3.2% | 6.9% |

All three readings agree TEAM VISION is the clear favourite; they disagree only on by how
much, and Elo's 46% is the overconfidence the validation measured. The 90-day variant is
**not validated** — that window is too thin to fit anything on — and is reported only to
bound how much the answer depends on the 18-month window.

### The one place the model and the results disagree

**Nigma Galaxy went 4-1 and rates last of the eight.** Eighteen months of history outweighs
five series, and Glicko-2 moved them only +54 points. The 90-day column is the check on
this: it lifts them from 6.1% to 6.9% — barely. The model is saying their run was real but
small relative to a long, weaker record, and the RD of 41 (the widest in the field) is it
admitting the uncertainty. The mirror image is **Team Yandex**, rated third on 3-3.

---

## 3. Predictions — which bracket to submit

The compendium does not ask for a champion, it asks for a **filled bracket**: a winner for
each of the fourteen main-event series, paid on a steeply escalating table (1 correct = 120,
7 = 3,360, 14 = 12,000). Two consequences follow.

A bracket must be **self-consistent** — you cannot pick a grand-final winner without also
advancing that team through every prior round — so the fourteen picks are one joint choice.
There are exactly 2^14 = **16,384 legal brackets**, few enough to enumerate exhaustively
rather than search, which `src/main_event_bracket.py` does.

And because the payoff is **convex**, maximising expected *hits* and maximising expected
*points* are different problems: a bracket that commits to one team's path has correlated
outcomes and therefore more upside for the same hit count. Both were optimised. On a paired
comparison over the same 100,000 simulated tournaments, the points-optimal bracket beats the
hits-optimal one by **+5.4 points ± 6.5 (95% CI)** — inside Monte Carlo noise. So the
recommendation is the hits-optimal bracket, which has the advantage of being computed
exactly from the marginals rather than sampled.

| Slot | Pick | P(wins this slot) |
|---|---|---|
| UB QF1 | Team Spirit | 51.2% |
| UB QF2 | **TEAM VISION** | 60.0% |
| UB QF3 | Team Yandex | 51.7% |
| UB QF4 | Team Falcons | 57.7% |
| UB SF1 | **TEAM VISION** | 37.1% |
| UB SF2 | Team Falcons | 29.2% |
| UB Final | **TEAM VISION** | 22.1% |
| LB R1-A | BetBoom Team | 31.3% |
| LB R1-B | Team Liquid | 27.7% |
| LB QF-A | BetBoom Team | 15.7% |
| LB QF-B | Team Spirit | 14.2% |
| LB Semi | BetBoom Team | 12.1% |
| LB Final | Team Falcons | 14.0% |
| **Grand Final** | **TEAM VISION** | **25.8%** |

Expect **4.5 of 14** correct, worth about **1,850 points**. The full distribution:

| Correct | Probability | Points |
|---|---|---|
| 0 | 3.0% | 0 |
| 1-3 | 35.1% | 120-720 |
| 4-6 | 40.5% | 1,200-2,520 |
| 7-9 | 18.3% | 3,360-5,400 |
| 10+ | 2.6% | 6,600+ |

`P(7 or more correct) = 21.4%`. Nobody should expect to fill this bracket well — eight
near-peer teams over fourteen series is genuinely close to noise past the first round, and
any tool promising more is fitting it.

## 4. Fantasy

### The banner is the scoring function

Only stats sitting on an emblem score at all. The multipliers were transcribed from the
in-game banner and then re-derived from the quality and trait rules — all fifteen reproduce
exactly (`docs/MAIN_EVENT.md` §4). What each emblem is worth, measured over the group stage:

| Slot | Emblem weights | What drives the score |
|---|---|---|
| Core | Creep Score 250%, Teamfight 110%, Madstone 200%, Stuns 300%, GPM 300% | GPM 38% + Creep Score 36% of measured points; **Stuns has the widest spread**, so the offlaner decides the slot |
| Mid | Deaths 270%, Lotuses 240%, Teamfight 220%, Creep Score 220%, Stuns 130% | Teamfight 32%, Deaths 31%, Creep Score 29% — all three near-uniform across mids |
| Support | Smokes 270%, Courier 150%, Lotuses 270%, Stuns 170%, Watchers 180% | **Smokes 52%** of measured points; Watchers not measurable |

**Deaths is a positive, not a penalty.** It scores `1950 - 195 x deaths`, so a death-free game
is worth 1950 at 100% and it only turns negative past ten deaths. The 270% mid emblem is a
bounty on a low-death midlaner.

### The scoring rule, quoted from the client

> "For each role, each player's score is calculated individually in every game they
> participate in... We then **average the score of all players for a role** and use that to
> decide the final score for a game. The **top two scoring games within a series** are used
> to get the role's final score for the match. **If a role participates in more than one
> series in a period, the best scoring series will be used.**"

That last sentence is the single most important fact in this section. A period's score is
**not a running total** — only your best series counts. So the number of matches a team plays
is nearly worthless, and per-series rate is almost everything. Under a running-total reading
TEAM VISION sweep all three slots on volume; under the real rule they win only the support
slot. The pipeline computes both and reports the difference.

The averaging is the other thing that is easy to get backwards: a duo's two players are
averaged **per game**, and only then are the two best games chosen. Selecting each player's
own best games and combining afterwards optimises the pair twice.

### Method

Rates come from the 109 fully parsed group-stage games — same patch, same field, same
opponents — rather than a historical window spanning other patches. Three corrections:

1. **Shrinkage.** 10-17 games per team-slot is thin. Each team's rate is pulled toward the
   pool mean by an empirical-Bayes weight computed from the observed variance components,
   pooled over all sixteen teams. It lands near 0.4-0.6 — heavy, and correctly so: under
   this banner mids genuinely differ by only about 5%.
2. **Series shape.** Projections run through the real pipeline: sample how many series the
   team plays and how long each goes, sum the two best games of each, keep the best series.
3. **Form correction.** A won game is worth 12-18% more fantasy points than a lost one. Teams
   that went 4-0 and 4-1 banked those rates partly against teams now eliminated, and the
   ratings expect 45-57% win rates from here. Rates are re-mixed at the expected main-event
   win rate.

### The lineup

The prefix applies to every player, so **the mid pick and the prefix are one joint choice**,
not two. All 512 lineup x 8 prefix combinations were evaluated together.

| Slot | Pick | Players | Action |
|---|---|---|---|
| **Core** | **Team Spirit** | Yatoro + Collapse | change from BetBoom — worth ~1% |
| **Mid** | **Team Falcons** | Malr1ne | **keep** — already optimal |
| **Support** | **TEAM VISION** | 9Class + Dukalis | **must change** — LGD Gaming is eliminated |
| **Prefix** | **Golden** | +8% on yellow/brown heroes | **keep** — already optimal |
| **Suffix** | **the Clutch** | +16% in a decider | change from *the Patient* |

Projected total **69,310**, and this is the best of all 512 lineups. Keeping BetBoom at core
scores 68,652 — **99.05%** — so the only change that genuinely matters is the support slot.

Per-slot rankings, as a share of that slot's leader:

| Rank | Core | Mid | Support |
|---|---|---|---|
| 1 | Team Spirit 100% | BetBoom Team 100% | **TEAM VISION 100%** |
| 2 | BetBoom Team 97.7% | Team Falcons 99.2% | Team Yandex 90.6% |
| 3 | TEAM VISION 95.6% | Nigma Galaxy 98.9% | Nigma Galaxy 84.2% |
| 4 | Team Falcons 93.5% | 1w Team 96.3% | Team Spirit 84.1% |

Bootstrap over 2,000 resamples of the group-stage games, with the same shrinkage and form
correction applied:

- **Core** — Team Spirit 47%, BetBoom 31%, TEAM VISION 11%
- **Mid** — BetBoom 34%, Team Falcons 31%, Nigma Galaxy 22% — **a genuine three-way tie**
- **Support** — TEAM VISION 69%, Team Yandex 23%

The mid slot's top three sit within **1.1%** of each other, which is well inside the
estimation error. Malr1ne is recommended not because he is clearly best on rate — he is
second by 0.8% — but because he plays yellow or brown heroes 34% of the time, which is what
makes Golden the best prefix, and that is worth more than the 0.8%. gpk~ plays them 2% of the
time; picking him drops the best prefix to Elemental at +2.13% and the whole roster with it.

### The watcher gap

`Watchers Taken` is 1.80x on the support banner and is **not recorded by OpenDota anywhere**
— checked exhaustively (`docs/MAIN_EVENT.md` §5), about 29% of that banner's weight. Adding
third-party per-pair watcher values as a sensitivity **does not change the pick**: TEAM VISION
still leads. It is the largest single unmeasured quantity in this analysis.

### Suffix

Every suffix is a conditional percentage. Rather than pricing them as `bonus x P(condition)`,
each is run through the real scoring pipeline, because that pipeline is not neutral: a bonus
landing at random is worth *more* than its headline percent (a boosted series is likelier to
become the one that counts), while a bonus landing on a player's bad games is worth far
*less* (those games are dropped twice — once by the two-best rule, again by best-series).

| Suffix | Bonus | Expected uplift | Why |
|---|---|---|---|
| **the Clutch** | +16% | **+4.08%** | 21 of 44 group-stage series reached a decider |
| the Lucky | +21% | +2.80% | last digit of a duration is 1-in-10 by construction |
| the Underdog | +6% | +2.25% | pays on lost games — the ones the pipeline discards |
| the Tormented | +23% | +0.04% | 2 Tormentor deaths in 1,090 player-games |
| the Cruel | +13% | +0.04% | 3 fountain deaths in 1,090 player-games |
| the Decisive | +24% | +0.00% | 2 of 109 games ended under 25 minutes |
| the Flayed Twins Acolyte | +9% | +0.00% | 0 of 109 games |
| **the Patient** | +23% | **+0.00%** | **0 of 109 games** — median first blood 1:36 |

**Your current suffix pays nothing.** "the Patient" needs first blood to not happen before
10:00, which did not occur once in the entire group stage. Switching to the Clutch is free
and worth about **+4%**.

### Prefix

| Prefix | Bonus | Expected uplift (with the recommended lineup) |
|---|---|---|
| **Golden** *(current — keep)* | +8% yellow/brown | **+2.59%** |
| Crimson | +6% red | +2.15% |
| Elemental | +8% aquatic/fiery/icy | +1.79% |
| Heroic | +9% caped/masked | +1.57% |
| Otherworldly | +7% undead/demon/spirit | +1.23% |
| Royal | +10% purple | +1.22% |
| Cerulean | +11% blue | +1.07% |
| Emerald | +6% green | +1.04% |

**Caveat.** Valve's hero-colour tags live in the client's `npc_heroes.txt` "Adjectives"
blocks and are exposed by no public API, so this leans on third-party per-player frequencies
— the weakest input in the report. Golden's margin over Crimson is 0.44 points, which is
comfortable but not decisive. The useful part is that the answer is "change nothing".

## 5. Known gaps

- **Watchers Taken is unmeasurable** and is ~29% of the support banner. Handled as a
  sensitivity, never imputed. Largest *measurement* gap in the fantasy analysis.
- **Hero-colour frequencies are third-party**, and the prefix is now load-bearing: it is what
  makes Malr1ne the mid pick over gpk~. This is the weakest input in the report.
  Cross-checked against this pipeline's own measurements on the four support stats that
  *are* measurable, the same source's rate tables show a Spearman rank correlation of only
  +0.20 to +0.65 — the two samples disagree about which duo is best. Its watcher and colour
  numbers inherit that uncertainty.
- **Lotuses are a proxy**, counted from `famango` item uses; OpenDota exposes no pickup event.
- **Sample size.** TEAM VISION and Nigma Galaxy played only 10 games each, having gone 4-0
  and 4-1. Their rates are the least reliable in the field, which is exactly what the
  shrinkage and the bootstrap confidence numbers are for.
- **Elo beat Glicko-2 on the 44 out-of-sample series**, contradicting the walk-forward
  result on which the model choice rests. n=44; unresolved.
- **The tier-and-trait composition rule** has a documented alternative (multiplicative
  rather than additive). The additive reading is used because it reproduces the real banner
  exactly; the alternative changes no pick.
- **Grand Final scoring assumption:** a Bo5 is assumed to score the two best games like any
  other match. Not independently verified.

---

## 6. Reproducing

```bash
python -m src.ingest.opendota        # match log through as_of_date
python -m src.ingest.liquipedia
python -m src.transform.series
python -m src.transform.identity
python -m src.ingest.teams
python -m src.ingest.groupstage      # TI 2026 results, with format assertions
python -m src.validate.walkforward   # the gate
python -m src.score_groupstage       # frozen model vs what happened
python -m src.main_event             # bracket simulation
python -m src.main_event_fantasy     # slot selection
python -m src.main_event_titles      # title choice + sensitivities
```

---

Tournament metadata, format and bracket from [Liquipedia](https://liquipedia.net/dota2/)
(CC-BY-SA 3.0). Match data from [OpenDota](https://www.opendota.com/) and the Steam Web API.
Fantasy emblem rules and reference tables from
[dota2-fantasy-optimizer-2026](https://github.com/Kadadji1/dota2-fantasy-optimizer-2026),
with provenance and limitations recorded in `data/manual/fantasy_reference.json`.
