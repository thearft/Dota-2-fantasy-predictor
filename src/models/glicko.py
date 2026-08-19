"""Phase 4 — Glicko-2, weekly rating periods.

The point of running this alongside Elo is RD. Several TI 2026 teams last played weeks
before the event; Elo reports a point estimate that hides how stale it is, while Glicko-2
widens their deviation and therefore widens their placement interval. Where the two models
disagree is itself information about how much to trust the output.

Uses the `glicko2` package for the per-period update, with a thin wrapper that handles
periodisation, teams that sit out a period (RD grows), and the same context weighting as
Elo — applied by repeating a result's influence rather than by scaling K, since Glicko-2
has no K.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import pandas as pd

SCALE = 173.7178  # Glickman's conversion between Glicko and Glicko-2 scales


@dataclass
class GlickoParams:
    tau: float = 0.5
    rating_period_days: int = 7
    initial_rating: float = 1500.0
    initial_rd: float = 350.0
    initial_vol: float = 0.06

    @classmethod
    def from_config(cls, cfg: dict) -> "GlickoParams":
        g = cfg["glicko2"]
        return cls(
            tau=float(g["tau"]),
            rating_period_days=int(g["rating_period_days"]),
            initial_rating=float(cfg["elo"]["initial_rating"]),
            initial_rd=float(g["initial_rd"]),
            initial_vol=float(g["initial_vol"]),
        )


class Glicko2Model:
    """Weekly-period Glicko-2 over the game log."""

    def __init__(self, params: GlickoParams):
        self.p = params
        self.rating: dict[int, float] = {}
        self.rd: dict[int, float] = {}
        self.vol: dict[int, float] = {}

    def _ensure(self, team: int) -> None:
        if team not in self.rating:
            self.rating[team] = self.p.initial_rating
            self.rd[team] = self.p.initial_rd
            self.vol[team] = self.p.initial_vol

    def expected(self, a: int, b: int) -> float:
        """P(a beats b), accounting for both teams' deviation."""
        self._ensure(a)
        self._ensure(b)
        mu_a = (self.rating[a] - self.p.initial_rating) / SCALE
        mu_b = (self.rating[b] - self.p.initial_rating) / SCALE
        phi = math.sqrt((self.rd[a] / SCALE) ** 2 + (self.rd[b] / SCALE) ** 2)
        g = 1.0 / math.sqrt(1.0 + 3.0 * phi**2 / math.pi**2)
        return 1.0 / (1.0 + math.exp(-g * (mu_a - mu_b)))

    def _update_period(self, results: dict[int, list[tuple[int, float, float]]]) -> None:
        """One rating period. `results[team] = [(opponent, score, weight), ...]`."""
        import glicko2

        snapshot = {t: (self.rating[t], self.rd[t], self.vol[t]) for t in self.rating}
        for team, games in results.items():
            self._ensure(team)
            r, rd, vol = snapshot.get(team, (self.p.initial_rating, self.p.initial_rd, self.p.initial_vol))
            player = glicko2.Player(rating=r, rd=rd, vol=vol)
            player._tau = self.p.tau

            opp_r, opp_rd, outcomes = [], [], []
            for opp, score, weight in games:
                orr, ord_, _ = snapshot.get(
                    opp, (self.p.initial_rating, self.p.initial_rd, self.p.initial_vol)
                )
                # Context weight is applied by repeating the result; Glicko-2 exposes no
                # per-game weight, and repetition is the standard equivalent.
                reps = max(1, int(round(weight * 2)))
                for _ in range(reps):
                    opp_r.append(orr)
                    opp_rd.append(ord_)
                    outcomes.append(score)
            if outcomes:
                player.update_player(opp_r, opp_rd, outcomes)
                self.rating[team] = player.rating
                self.rd[team] = player.rd
                self.vol[team] = player.vol

        # Teams that did not play this period: deviation grows toward the prior.
        for team in list(self.rating):
            if team not in results:
                phi = self.rd[team] / SCALE
                phi = math.sqrt(phi**2 + self.vol[team] ** 2)
                self.rd[team] = min(self.p.initial_rd, phi * SCALE)

    def run(self, games: pd.DataFrame, snapshot_times: list[float] | None = None) -> dict:
        """Chronological pass in weekly periods, recording pre-period predictions."""
        period_s = self.p.rating_period_days * 86400
        ts = games["ts"].to_numpy()
        a_ids = games["team_a_id"].to_numpy()
        b_ids = games["team_b_id"].to_numpy()
        a_won = games["a_won"].to_numpy()
        weights = games["w_context"].to_numpy()

        pre_p = [0.5] * len(games)
        snaps: dict[float, dict] = {}
        pending = sorted(snapshot_times or [])
        si = 0

        origin = ts[0] if len(ts) else 0
        current = origin
        buffer: dict[int, list[tuple[int, float, float]]] = defaultdict(list)

        for i in range(len(games)):
            now = ts[i]
            while now >= current + period_s:
                if buffer:
                    self._update_period(buffer)
                    buffer = defaultdict(list)
                current += period_s
                while si < len(pending) and pending[si] <= current:
                    snaps[pending[si]] = {
                        "rating": dict(self.rating), "rd": dict(self.rd)}
                    si += 1

            a, b = int(a_ids[i]), int(b_ids[i])
            pre_p[i] = self.expected(a, b)
            sa = 1.0 if a_won[i] else 0.0
            buffer[a].append((b, sa, float(weights[i])))
            buffer[b].append((a, 1.0 - sa, float(weights[i])))

        if buffer:
            self._update_period(buffer)
        while si < len(pending):
            snaps[pending[si]] = {"rating": dict(self.rating), "rd": dict(self.rd)}
            si += 1

        return {
            "pre_game_p_a": pre_p,
            "snapshots": snaps,
            "final": {"rating": dict(self.rating), "rd": dict(self.rd), "vol": dict(self.vol)},
        }
