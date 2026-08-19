"""Phase 4 — Elo with tier/LAN context weighting, inactivity decay and roster shock.

    E_a = 1 / (1 + 10 ** ((R_b - R_a) / 400))
    R_a' = R_a + K * w_context * (S_a - E_a)      w_context = tier_weight * lan_weight

Fitted on games (~2x the observations of series); evaluated on series.

Decay and roster shock are applied lazily — when a team next appears, its idle time and
any roster changes since its last game are settled first. That is equivalent to applying
them continuously but costs nothing for the thousands of teams that never play again.

Snapshots: one pass records the rating vector at each walk-forward boundary, so a whole
12-fold evaluation costs one sweep of the match log rather than twelve.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


@dataclass
class EloParams:
    initial_rating: float = 1500.0
    k_factor: float = 32.0
    decay_start_days: float = 45.0
    decay_rate_per_week: float = 0.02
    roster_shock_alpha: float = 0.6
    tier_weight: dict[str, float] = field(default_factory=dict)
    lan_weight: dict[str, float] = field(default_factory=dict)
    # Divisor used when turning a rating gap into a probability. Rating *updates* always
    # use the standard 400, so Elo keeps its usual semantics; this is a separate,
    # holdout-fitted calibration for prediction. It is needed: with the standard 400 the
    # model picks tier-1 winners at 59.5% accuracy but reports ~66% confidence, which is
    # overconfidence, and log-loss lands the wrong side of a coin flip because of it.
    pred_scale: float = 400.0

    @classmethod
    def from_config(cls, cfg: dict, **overrides) -> "EloParams":
        e = cfg["elo"]
        p = cls(
            initial_rating=float(e["initial_rating"]),
            k_factor=float(e["k_factor"]),
            decay_start_days=float(e["decay_start_days"]),
            decay_rate_per_week=float(e["decay_rate_per_week"]),
            roster_shock_alpha=float(e["roster_shock_alpha"]),
            tier_weight=dict(e["tier_weight"]),
            lan_weight=dict(e["lan_weight"]),
        )
        for k, v in overrides.items():
            setattr(p, k, v)
        return p

    def context_weight(self, tier: str | None, is_lan: bool | None) -> float:
        tw = self.tier_weight.get(tier or "unknown", self.tier_weight.get("unknown", 1.0))
        key = "unknown" if is_lan is None else ("lan" if is_lan else "online")
        return tw * self.lan_weight.get(key, 1.0)


def expected_score(r_a: float, r_b: float, scale: float = 400.0) -> float:
    """Elo expectation. `scale` is 400 for rating updates; predictions use the fitted one."""
    return 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / scale))


def series_win_prob(p_game: float, bo: int) -> float:
    """P(win a Bo_n) from a per-game probability, first to ceil(n/2).

    Games are treated as independent. They are not perfectly — momentum and draft
    adaptation exist — but the bias is small and stating it beats fitting a second model
    on far fewer observations.
    """
    if bo <= 1:
        return p_game
    if bo % 2 == 0:
        # A Bo2 is not first-to-N: both games are played and 1-1 is a legitimate draw, so
        # a single win probability is not defined for it. Bo2s are excluded from
        # series-level scoring rather than forced into this formula.
        raise ValueError(f"series_win_prob is undefined for an even format (Bo{bo})")
    need = bo // 2 + 1
    total = 0.0
    for losses in range(need):
        total += math.comb(need - 1 + losses, losses) * (p_game ** need) * ((1 - p_game) ** losses)
    return total


class EloModel:
    def __init__(self, params: EloParams):
        self.p = params
        self.ratings: dict[int, float] = {}
        self.last_played: dict[int, float] = {}   # epoch seconds
        self.games_seen: dict[int, int] = {}

    # ------------------------------------------------------------------ internals

    def _settle(self, team: int, now: float, roster_changes: dict[int, list[tuple[float, float]]]) -> float:
        """Bring a team's rating up to `now`: inactivity decay, then roster shock."""
        r = self.ratings.get(team)
        if r is None:
            self.ratings[team] = self.p.initial_rating
            self.last_played[team] = now
            return self.p.initial_rating

        last = self.last_played.get(team, now)
        mean = self.p.initial_rating

        idle_days = (now - last) / 86400.0
        if idle_days > self.p.decay_start_days and self.p.decay_rate_per_week > 0:
            weeks = (idle_days - self.p.decay_start_days) / 7.0
            shrink = (1.0 - self.p.decay_rate_per_week) ** weeks
            r = mean + (r - mean) * shrink

        # Roster shock: R' = R - alpha * w * (R - pool_mean), w = players_changed / 5
        for ts, frac in roster_changes.get(team, ()):
            if last < ts <= now:
                r = r - self.p.roster_shock_alpha * frac * (r - mean)

        self.ratings[team] = r
        return r

    # ------------------------------------------------------------------ public

    def run(
        self,
        games: pd.DataFrame,
        roster_changes: dict[int, list[tuple[float, float]]] | None = None,
        snapshot_times: list[float] | None = None,
    ) -> dict:
        """Single chronological pass. Returns pre-game probabilities and snapshots."""
        roster_changes = roster_changes or {}
        snaps: dict[float, dict[int, float]] = {}
        pending = sorted(snapshot_times or [])
        si = 0

        ts = games["ts"].to_numpy()
        a_ids = games["team_a_id"].to_numpy()
        b_ids = games["team_b_id"].to_numpy()
        a_won = games["a_won"].to_numpy()
        weights = games["w_context"].to_numpy()

        pre_p = np.empty(len(games), dtype=float)
        k = self.p.k_factor

        for i in range(len(games)):
            now = ts[i]
            while si < len(pending) and pending[si] <= now:
                snaps[pending[si]] = {
                    "ratings": dict(self.ratings), "last_played": dict(self.last_played)}
                si += 1

            a, b = int(a_ids[i]), int(b_ids[i])
            ra = self._settle(a, now, roster_changes)
            rb = self._settle(b, now, roster_changes)

            ea = expected_score(ra, rb)
            pre_p[i] = ea

            sa = 1.0 if a_won[i] else 0.0
            delta = k * weights[i] * (sa - ea)
            self.ratings[a] = ra + delta
            self.ratings[b] = rb - delta
            self.last_played[a] = now
            self.last_played[b] = now
            self.games_seen[a] = self.games_seen.get(a, 0) + 1
            self.games_seen[b] = self.games_seen.get(b, 0) + 1

        while si < len(pending):
            snaps[pending[si]] = {
                "ratings": dict(self.ratings), "last_played": dict(self.last_played)}
            si += 1

        return {
            "pre_game_p_a": pre_p,
            "snapshots": snaps,
            "final": dict(self.ratings),
            "last_played": dict(self.last_played),
            "games_seen": dict(self.games_seen),
        }

    def rating_at(self, team: int, at_ts: float, snap: dict) -> float:
        """Rating from a snapshot, decayed forward to `at_ts`.

        A snapshot taken at T is stale for a game played weeks later; without this the
        idle-decay term silently stops applying exactly where it matters most — teams
        that qualified early and then went quiet before the event.
        """
        r = snap["ratings"].get(team)
        if r is None:
            return self.p.initial_rating
        last = snap["last_played"].get(team, at_ts)
        idle_days = (at_ts - last) / 86400.0
        if idle_days > self.p.decay_start_days and self.p.decay_rate_per_week > 0:
            weeks = (idle_days - self.p.decay_start_days) / 7.0
            mean = self.p.initial_rating
            r = mean + (r - mean) * (1.0 - self.p.decay_rate_per_week) ** weeks
        return r


def prepare_games(df: pd.DataFrame, params: EloParams) -> pd.DataFrame:
    """Attach epoch seconds, outcome and context weight."""
    out = df.copy()
    # DuckDB hands pandas datetime64[us], so a raw astype("int64") yields microseconds.
    # Casting to second resolution first makes the unit explicit and resolution-proof.
    out["ts"] = out["start_time"].astype("datetime64[s]").astype("int64")
    out["a_won"] = out["winner_id"] == out["team_a_id"]
    # is_lan arrives as a nullable boolean; pd.NA is not None and raises on truthiness.
    # Unknown must stay unknown here rather than collapsing to False (hard rule 2).
    lan = [None if pd.isna(v) else bool(v) for v in out["is_lan"]]
    tiers = [None if pd.isna(t) else t for t in out["tier"]]
    out["w_context"] = [params.context_weight(t, l) for t, l in zip(tiers, lan)]
    return out.sort_values("ts", kind="mergesort").reset_index(drop=True)


def load_roster_changes(con, initial_rating: float) -> dict[int, list[tuple[float, float]]]:
    """team_id -> [(epoch, fraction_of_roster_changed)]."""
    rows = con.execute(
        "SELECT team_id, change_date, players_out, players_in FROM roster_changes"
    ).fetchall()
    out: dict[int, list[tuple[float, float]]] = {}
    for team_id, change_date, out_n, in_n in rows:
        import datetime

        ts = datetime.datetime.combine(change_date, datetime.time(), datetime.timezone.utc).timestamp()
        frac = min(1.0, max(int(out_n or 0), int(in_n or 0)) / 5.0)
        out.setdefault(int(team_id), []).append((ts, frac))
    for v in out.values():
        v.sort()
    return out
