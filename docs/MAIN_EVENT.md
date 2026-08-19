# Main event — verification findings

Companion to `docs/PHASE0.md`, covering everything that had to be established after the
group stage finished and before the main event could be simulated. Same standard: nothing
here is assumed from how these things usually work.

Written 2026-08-16, against data pinned to `[data].as_of_date = 2026-08-17`.

---

## 1. The group stage, reconstructed and checked against its own predicted shape

`src/ingest/groupstage.py` pulls the event's game log from OpenDota (league **19719**) and
rebuilds it. Every check is an assertion that stops the pipeline, not a warning.

| Check | Result |
|---|---|
| Games ingested | 109, all with a Valve `series_id` — no time-gap clustering needed |
| Series reconstructed | 44 |
| Teams present | 16 |
| Round shape | **[8, 8, 8, 8, 7] + 5** |
| Every Swiss match pairs equal records | **passes** |
| Final Swiss record distribution | **4-0:1, 4-1:2, 3-2:5, 2-3:5, 1-4:2, 0-4:1** |
| Playoff field size | 8 |

The round shape and the record distribution are the two numbers `docs/PHASE0.md` *derived*
on 2026-08-04, before a game was played, from the observation that the round-5 bracket
template had seven matches rather than eight. Both came back exactly right, including the
prediction that the 4-0 team and the 0-4 team would play no fifth match. The format reading
the whole project rests on is now confirmed by results rather than by inference.

### Final standings

| Record | Teams | Outcome |
|---|---|---|
| 4-0 | TEAM VISION | straight to playoffs |
| 4-1 | Nigma Galaxy, Team Liquid | straight to playoffs |
| 3-2 | Team Falcons, Team Spirit, 1w Team, LGD Gaming, Aurora Gaming | elimination round |
| 2-3 | BetBoom Team, Team Yandex, Vici Gaming, GamerLegion, Team Resilience | elimination round |
| 1-4 | OG, Xtreme Gaming | eliminated |
| 0-4 | HULIGANI | eliminated |

Elimination round, five Bo3s, five winners through:

| Match | Result |
|---|---|
| Team Falcons (3-2) vs Vici Gaming (2-3) | Falcons 2-0 |
| Aurora Gaming (3-2) vs BetBoom Team (2-3) | **BetBoom 2-0** — the lower seed |
| Team Spirit (3-2) vs Team Resilience (2-3) | Spirit 2-1 |
| 1w Team (3-2) vs GamerLegion (2-3) | 1w 2-0 |
| LGD Gaming (3-2) vs Team Yandex (2-3) | **Yandex 2-1** — the lower seed |

Two of the five went to the 2-3 seed, which is the single most consequential fact for
fantasy: **LGD Gaming and Aurora Gaming are out.**

---

## 2. Roster drift at the event

The pre-event roster resolution had all 80 players. Checked against who actually appeared:

- **LGD Gaming played Topson at mid, not TaiLung** — 16 games. A pre-event roster is a
  claim about who will play, not a fact, and this is why the check exists. The pipeline
  raises unless the drift is a clean one-for-one swap inside a single team, which this is.

LGD were eliminated, so it does not affect the main event. It would have mattered a great
deal if they had qualified, since the group-stage fantasy pick had LGD in the support slot.

---

## 3. Main-event format and bracket wiring

**Source:** `The_International/2026/Main_Event`, fetched 2026-08-16 (CC-BY-SA, Liquipedia).

Bracket template **`Bracket/8U4L2DSL1D`**, with fourteen match slots. All eight qualifiers
start in the **upper** bracket — the lower bracket is fed only by upper-bracket losers,
so nobody carries a group-stage loss into the playoffs. Grand Final is Bo5, everything
else Bo3.

The quarterfinal draw is already published:

| Slot | Match | Time (CST) |
|---|---|---|
| UB QF1 | 1w Team vs Team Spirit | Aug 20, 10:00 |
| UB QF2 | TEAM VISION vs BetBoom Team | Aug 20, 13:00 |
| UB QF3 | Team Liquid vs Team Yandex | Aug 20, 16:00 |
| UB QF4 | Nigma Galaxy vs Team Falcons | Aug 20, 19:00 |

### The lower-bracket wiring, recovered rather than assumed

The 2026 page leaves every lower-bracket slot empty, so it does not say who plays whom.
Rather than apply the convention that "brackets usually cross", the wiring was recovered
from **`The_International/2025/Main_Event`**, which renders the *identical* template with
real results. Tracing all fourteen matches of that event:

| 2025 slot | Teams | Implies |
|---|---|---|
| UB QF1-4 | XG–Tundra, PARIVISION–HEROIC, Tidebound–Falcons, BetBoom–Nigma | — |
| UB SF1 | XG vs PARIVISION | SF1 = W(QF1) vs W(QF2) |
| UB SF2 | Falcons vs BetBoom | SF2 = W(QF3) vs W(QF4) |
| LB R1-A | Tundra vs HEROIC | **L(QF1) vs L(QF2)** |
| LB R1-B | Tidebound vs Nigma | **L(QF3) vs L(QF4)** |
| LB QF-A | BetBoom vs HEROIC | **L(SF2) vs W(LB R1-A)** — crossed |
| LB QF-B | XG vs Nigma | **L(SF1) vs W(LB R1-B)** — crossed |
| LB SF | BetBoom vs XG | W(LB QF-A) vs W(LB QF-B) |
| LB Final | PARIVISION vs XG | L(UBF) vs W(LB SF) |
| Grand Final | Falcons 3-2 XG | Bo5 |

The cross in the lower quarterfinals is what prevents an immediate rematch. This is encoded
in `src/sim/bracket.py::BRACKET` and is the only structural element in the main-event model
not stated directly on the 2026 page.

**Matches played** therefore runs from 2 (out in LB round 1) to 6 (lose the quarterfinal,
then win the whole lower bracket). The champion via the upper bracket plays only 4.

---

## 4. The fantasy ruleset — derived, then confirmed against the client

The scoring numbers and emblem rules were reconstructed from community sources first, and
only afterwards checked against the **in-client glossary itself**. Recording the order
matters: the reconstruction was validated *before* the authoritative text was available, by
reproducing the fifteen emblem percentages displayed on the actual in-game banner from the
rules alone. The glossary then confirmed every part of it.

### What the client says, verbatim

> "For each role, each player's score is calculated individually in every game they
> participate in. Players receive points only for the stats present on their War Banner,
> amplified if any of the conditions of your coach Titles are met. We then average the score
> of all players for a role and use that to decide the final score for a game. The top two
> scoring games within a series are used to get the role's final score for the match. **If a
> role participates in more than one series in a period, the best scoring series will be
> used.**"

Three consequences, in descending order of how much they move the answer:

1. **Only the best series counts.** Expected matches is therefore nearly worthless as a
   fantasy variable. Under a running-total reading TEAM VISION win all three slots on volume;
   under the real rule they win only support. This one sentence moved two of three picks.
2. **A duo is averaged per game, then the two best games are taken** — in that order.
   Selecting each player's own best games and combining afterwards optimises the pair twice
   and inflates every duo.
3. **Only banner stats score**, so the banner is the scoring function, not a modifier on one.

All eighteen base stat values in `[main_event_fantasy.points]` match the glossary exactly, as
do the five quality tiers, the five traits, and the red/blue/green stat groupings. The
reward table is percentile-based, so fantasy is scored **relative to every other submitted
roster**.

### The pre-confirmation test that made this trustworthy

Rules under test — tier bonuses `I/II/III/IV/V = +10/+30/+60/+100/+150`, and five traits:
*Friendly* (+50% if the banner has ≥3 Friendly), *Unique* (+30% if it is the only Unique),
*Fractal* (+60% if all five tiers differ), *Benevolent* (+20% to each adjacent emblem),
*Vampiric* (+50% to itself, −10% to each adjacent).

All fifteen reproduce **exactly**, composing tier and trait bonuses *additively*:

| Slot | Emblem | Tier | Trait | Model | Banner |
|---|---|---|---|---|---|
| Core | Creep Score | IV | Friendly | 250% | 250% |
| Core | Teamfight | I | Unique | 110% | 110% |
| Core | Madstone | IV | Unique | 200% | 200% |
| Core | Stuns | V | Friendly | 300% | 300% |
| Core | GPM | V | Friendly | 300% | 300% |
| Mid | Deaths | V | Benevolent | 270% | 270% |
| Mid | Lotuses | IV | Benevolent | 240% | 240% |
| Mid | Teamfight | IV | Benevolent | 220% | 220% |
| Mid | Creep Score | IV | Friendly | 220% | 220% |
| Mid | Stuns | II | Fractal | 130% | 130% |
| Support | Smokes | V | Benevolent | 270% | 270% |
| Support | Courier Kills | I | Benevolent | 150% | 150% |
| Support | Lotuses | V | Benevolent | 270% | 270% |
| Support | Stuns | III | Friendly | 170% | 170% |
| Support | Watchers | II | Vampiric | 180% | 180% |

Two of these are strong tests rather than coincidences. The core banner's two Unique
emblems both show **0%** trait bonus, which is only correct if Unique really is conditional
on being the *only* Unique. And the mid banner's Friendly emblem shows **+20%**, not +50%,
because that banner has one Friendly and the +20% is coming from an adjacent Benevolent
neighbour instead — the label names the emblem's own trait while the number is the net of
all trait effects. Getting both right by chance is not plausible.

The emblem *colours* the same source declares (core = red/green/red/green/red, mid =
red/blue/green/red/green, support = blue/green/blue/green/blue) also match the banner slot
for slot.

**What this validates and what it does not.** It validates the emblem algebra and therefore
the banner multipliers used throughout. It does **not** validate the same author's
per-player rate tables, which come from their own historical sample — those are used only
where this pipeline cannot measure the quantity itself, and are flagged wherever they appear.

### A reading that was wrong, and how it was caught

One community source's optimizer code composes quality and trait **multiplicatively**
(`(1+quality) x (1+trait)`), which would make the core Creep Score emblem 300%, not the 250%
the game displays. The additive reading was kept because it reproduces the real banner
exactly; the multiplicative one is still run as a sensitivity in `src/main_event_titles.py`,
and changes no pick. The glossary's own wording ("+50% to the stat bonus") is ambiguous in
isolation — it is the banner's displayed totals that settle it.

## 4a. Predictions scoring

From the in-client HOW TO PLAY dialog. The bracket is **fourteen picks**, one per main-event
series, paid on how many are correct:

| Correct | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Points | 120 | 360 | 720 | 1200 | 1800 | 2520 | 3360 | 4320 | 5400 | 6600 | 7920 | 9360 | 10920 | 12000 |

The table is convex through 13, so maximising expected *points* is formally a different
problem from maximising expected *hits* — a bracket that commits to one team's path has
correlated outcomes and more upside. Both are optimised in `src/main_event_bracket.py` over
all 2^14 = 16,384 legal brackets. On a paired comparison across the same 100,000 simulated
tournaments the difference is **+5.4 points ± 6.5 (95% CI)**, i.e. inside Monte Carlo noise,
so the exactly-computable hits-optimal bracket is the recommendation.

---

## 5. Watchers Taken cannot be measured

`Watchers Taken` carries a 1.80x emblem on the support banner. It is not recoverable from
OpenDota. Checked directly, not assumed:

- Not a `player_matches` column (313 columns enumerated from `/api/schema`).
- Not a key in any parsed JSON field — `item_uses`, `killed`, `purchase` were enumerated
  exhaustively for the whole event; no key matches `watch`, `outpost` or `tower` other than
  the buildings.
- Not in `matches.objectives`: a full parsed match carries only `building_kill`,
  `CHAT_MESSAGE_COURIER_LOST`, `CHAT_MESSAGE_ROSHAN_KILL`, `CHAT_MESSAGE_AEGIS`,
  `CHAT_MESSAGE_MINIBOSS_KILL` and `CHAT_MESSAGE_FIRSTBLOOD`.
- Not in `permanent_buffs` (null for all 1,090 player-games).
- The strings `watcher`, `watch_tower` and `outpost` appear **zero** times in a complete
  parsed match JSON.

So it is excluded from the measured score rather than imputed, and handled as an explicit
sensitivity using third-party per-pair values. It accounts for roughly 29% of the support
banner's total weight — by far the largest single gap in this analysis.

Two other stats *were* recovered that the group-stage run had given up on:

- **Lotuses** are the `famango` / `great_famango` / `greater_famango` item family. Counted
  from `item_uses`. This is a close proxy rather than an exact count — OpenDota does not
  expose the pickup event, so a lotus acquired and not consumed is missed.
- **Tormentor kills** appear as `CHAT_MESSAGE_MINIBOSS_KILL`, and deaths *to* a Tormentor as
  `npc_dota_miniboss` in `killed_by`. Not on this banner, but they price the "the Tormented"
  suffix.

---

## 6. Sources

- Format, bracket, seeding, 2025 wiring: [Liquipedia](https://liquipedia.net/dota2/The_International/2026)
  (CC-BY-SA 3.0), fetched 2026-08-16 and cached under `data/raw/liquipedia_postgs/`.
- Match and player data: [OpenDota](https://www.opendota.com/), league 19719, all 109 games
  fully parsed.
- Fantasy emblem rules, scoring values, per-player hero-colour frequencies and reference
  watcher values: <https://github.com/Kadadji1/dota2-fantasy-optimizer-2026>, transcribed to
  `data/manual/fantasy_reference.json` with provenance and known limitations recorded there.
