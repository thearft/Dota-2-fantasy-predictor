"""Phase 5b — Monte Carlo of the TI 2026 main event (8-team double elimination).

Structure and seeding both come from Liquipedia rather than from an assumption:

  - The bracket template is `Bracket/8U4L2DSL1D`. All eight qualifiers start in the
    **upper** bracket; the lower bracket is fed only by upper-bracket losers.
  - The upper-bracket quarterfinal pairings are already published on
    `The_International/2026/Main_Event` and are read from config, not drawn.
  - Every match is Bo3 except the Grand Final, which is Bo5.

The lower-bracket wiring is the one thing the TI 2026 page does not state, because its
lower-bracket slots are still empty. It was recovered **empirically** from the completed
`The_International/2025/Main_Event`, which renders the identical template with real
results, by tracing every team through all fourteen matches:

  - LB round 1 pairs the quarterfinal losers as L(QF1) vs L(QF2), L(QF3) vs L(QF4).
  - The LB quarterfinals are **crossed**: the UB-semifinal loser meets the LB round-1
    winner from the *other* half, which is what stops an immediate rematch.

See `docs/MAIN_EVENT.md` for that trace. Nothing here is a convention assumed from how
brackets usually work.
"""
from __future__ import annotations

import random
from collections import defaultdict

import numpy as np

from ..common import require

# Match slots in the order Liquipedia names them, with each slot's two feeds.
# ("W", slot) = winner of that slot, ("L", slot) = loser, ("S", i) = seat i of the
# published quarterfinal draw.
BRACKET: dict[str, tuple] = {
    "UBQF1": (("S", 0), ("S", 1)),
    "UBQF2": (("S", 2), ("S", 3)),
    "UBQF3": (("S", 4), ("S", 5)),
    "UBQF4": (("S", 6), ("S", 7)),
    "UBSF1": (("W", "UBQF1"), ("W", "UBQF2")),
    "UBSF2": (("W", "UBQF3"), ("W", "UBQF4")),
    "UBF":   (("W", "UBSF1"), ("W", "UBSF2")),
    "LBR1A": (("L", "UBQF1"), ("L", "UBQF2")),
    "LBR1B": (("L", "UBQF3"), ("L", "UBQF4")),
    "LBQFA": (("L", "UBSF2"), ("W", "LBR1A")),   # crossed — verified against TI 2025
    "LBQFB": (("L", "UBSF1"), ("W", "LBR1B")),   # crossed — verified against TI 2025
    "LBSF":  (("W", "LBQFA"), ("W", "LBQFB")),
    "LBF":   (("L", "UBF"), ("W", "LBSF")),
    "GF":    (("W", "UBF"), ("W", "LBF")),
}
ORDER = list(BRACKET)                      # topologically sorted by construction
BO = {slot: (5 if slot == "GF" else 3) for slot in BRACKET}

# Where each slot's loser finishes. The Grand Final winner takes 1st.
PLACE_OF_LOSER = {
    "GF": 2, "LBF": 3, "LBSF": 4,
    "LBQFA": 5, "LBQFB": 5,      # joint 5th-6th
    "LBR1A": 7, "LBR1B": 7,      # joint 7th-8th
}


def play_series(p_game: float, bo: int, rng: random.Random) -> tuple[bool, int]:
    """Play a series game by game. Returns (side-A won, games played).

    Sampling game by game rather than drawing the series winner from a closed form keeps
    the winner and the series length consistent with each other — the fantasy model needs
    both, and a sweep and a decider are different objects to it. Games are treated as
    independent, which is the same assumption the closed-form series probability makes.
    """
    need = bo // 2 + 1
    a = b = 0
    while a < need and b < need:
        if rng.random() < p_game:
            a += 1
        else:
            b += 1
    return a == need, a + b


def series_prob(p_game: float, bo: int) -> float:
    """Closed-form P(win the series) — used only for reporting, not for the draw."""
    p = min(max(p_game, 1e-12), 1 - 1e-12)
    if bo == 3:
        return 3 * p**2 - 2 * p**3
    if bo == 5:
        return 10 * p**3 - 15 * p**4 + 6 * p**5
    raise ValueError(f"unsupported bo_format {bo}")


def run(seeding: list[int], p_matrix: np.ndarray, ids: list[int], *,
        n_sims: int = 100_000, seed: int = 42) -> dict:
    """Monte Carlo the whole bracket.

    `p_matrix[i][j]` is P(ids[i] beats ids[j]) in a single game; `seeding` is the eight
    team ids in published quarterfinal seat order.
    """
    require(len(seeding) == 8, f"main event takes 8 teams, got {len(seeding)}")
    require(sorted(seeding) == sorted(ids), "seeding and id list must contain the same teams")
    pos = {t: i for i, t in enumerate(ids)}
    pg = {(a, b): float(p_matrix[pos[a]][pos[b]]) for a in ids for b in ids if a != b}

    rng = random.Random(seed)
    placements = {t: np.empty(n_sims, dtype=np.int8) for t in ids}
    matches = {t: np.zeros(n_sims, dtype=np.int8) for t in ids}
    # winner of every slot in every run, as an index into `ids`. The bracket-prediction
    # game scores 14 picks jointly with an escalating payoff, so the marginals are not
    # enough — that objective needs the joint distribution.
    slot_matrix = np.empty((n_sims, len(ORDER)), dtype=np.int8)
    # games[t][n] = number of Bo3/Bo5 matches this team played that went exactly n games
    game_len = {t: defaultdict(int) for t in ids}
    slot_winner = {s: defaultdict(int) for s in ORDER}
    slot_pairing = {s: defaultdict(int) for s in ORDER}

    for it in range(n_sims):
        winner: dict[str, int] = {}
        loser: dict[str, int] = {}

        def resolve(feed):
            kind, ref = feed
            if kind == "S":
                return seeding[ref]
            return winner[ref] if kind == "W" else loser[ref]

        for si, slot in enumerate(ORDER):
            a, b = (resolve(f) for f in BRACKET[slot])
            slot_pairing[slot][(a, b) if a < b else (b, a)] += 1
            a_won, n = play_series(pg[(a, b)], BO[slot], rng)
            winner[slot], loser[slot] = (a, b) if a_won else (b, a)
            slot_winner[slot][winner[slot]] += 1
            slot_matrix[it, si] = pos[winner[slot]]
            for t in (a, b):
                matches[t][it] += 1
                game_len[t][n] += 1

        placements[winner["GF"]][it] = 1
        for slot, pl in PLACE_OF_LOSER.items():
            placements[loser[slot]][it] = pl

    out = {}
    for t in ids:
        pl, mt = placements[t], matches[t]
        total_matches = int(mt.sum())
        out[t] = {
            "p_champion": float(np.mean(pl == 1)),
            "p_grand_final": float(np.mean(pl <= 2)),
            "p_top3": float(np.mean(pl <= 3)),
            "p_top4": float(np.mean(pl <= 4)),
            "p_top6": float(np.mean(pl <= 6)),
            "place_dist": {int(k): float(np.mean(pl == k)) for k in (1, 2, 3, 4, 5, 7)},
            "exp_matches": float(np.mean(mt)),
            "matches_dist": {int(k): float(np.mean(mt == k)) for k in range(1, 7)},
            # P(a match this team plays goes exactly n games) — drives the top-2-of-n
            # fantasy correction.
            "game_len_mix": {int(k): v / total_matches for k, v in sorted(game_len[t].items())},
            "p90_place": (int(np.percentile(pl, 5)), int(np.percentile(pl, 95))),
        }
    return {
        "per_team": out,
        "slot_matrix": slot_matrix,
        "slot_order": list(ORDER),
        "ids": list(ids),
        "slot_winner_counts": {s: dict(c) for s, c in slot_winner.items()},
        "slot_pairing_counts": {s: {f"{a}|{b}": n for (a, b), n in c.items()}
                                for s, c in slot_pairing.items()},
        "n_sims": n_sims,
    }
