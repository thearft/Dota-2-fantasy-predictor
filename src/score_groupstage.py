"""Score the shipped group-stage prediction against what actually happened.

This is the cleanest validation the project will ever get, and it costs nothing: the
ratings in `output/group_stage_archive/ratings.csv` were frozen on 2026-08-04, published
before a game was played, and the group stage then produced **44 tier-1 Bo3 series between
exactly these sixteen teams**. That is a genuine out-of-sample test on the population the
model is actually used for — far better evidence than the 247 mixed tier-1 series the
walk-forward gate had to lean on.

It is scored honestly in both directions. If the frozen model beats a coin flip here, the
main-event numbers have earned some trust. If it does not, the main-event report has to
lead with that.

Run: python -m src.score_groupstage
"""
from __future__ import annotations

import csv
import json
import math

import numpy as np

from .common import DATA, OUTPUT, console, load_config, require

ARCHIVE = OUTPUT / "group_stage_archive"
EPS = 1e-15


def log_loss(p, y):
    p = np.clip(np.asarray(p, dtype=float), EPS, 1 - EPS)
    y = np.asarray(y, dtype=float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def brier(p, y):
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def series_prob(p_game: float, bo: int = 3) -> float:
    p = min(max(p_game, 1e-12), 1 - 1e-12)
    return 3 * p**2 - 2 * p**3 if bo == 3 else 10 * p**3 - 15 * p**4 + 6 * p**5


def load_frozen_ratings() -> dict[int, dict]:
    path = ARCHIVE / "ratings.csv"
    require(path.exists(), f"{path} missing — the pre-event ratings were not archived")
    out = {}
    for r in csv.DictReader(open(path)):
        out[int(r["team_id"])] = {
            "team": r["team"],
            "elo": float(r["elo_at_event"]),
            "glicko": float(r["glicko2_rating"]),
            "rd": float(r["glicko2_rd"]),
        }
    return out


def glicko_expected(ra, rda, rb, rdb) -> float:
    """Glicko-2's expectation, accounting for both deviations (Glickman's g/E)."""
    q = math.log(10) / 400.0
    g = 1.0 / math.sqrt(1.0 + 3.0 * q * q * (rda**2 + rdb**2) / (math.pi**2))
    return 1.0 / (1.0 + 10.0 ** (-g * (ra - rb) / 400.0))


def temper(p: float, temp: float) -> float:
    p = min(max(p, EPS), 1 - EPS)
    return 1.0 / (1.0 + math.exp(-math.log(p / (1 - p)) / temp))


def main() -> None:
    cfg = load_config()
    console.rule("[bold]Out-of-sample: the frozen 2026-08-04 model vs the real group stage")

    val = json.loads((ARCHIVE / "validation.json").read_text())
    scale = val["tuned_params"]["pred_scale"]
    temp = val["glicko2_validation"]["temperature"]
    R = load_frozen_ratings()

    gs_path = DATA / "ti2026_groupstage.json"
    require(gs_path.exists(),
            f"{gs_path} missing — run `python -m src.ingest.groupstage` first")
    gs = json.loads(gs_path.read_text())
    series = gs["series"]

    # The event registers teams under their current ids; the ratings are keyed by the
    # canonical entity the identity merge settled on (1w Team competes as `Iron Wing`,
    # Team Resilience under a second id). Fold event ids through the same map rather than
    # matching on names.
    ident = {int(k): int(v) for k, v in
             json.loads((DATA / "team_identity.json").read_text()).items()}
    canon = lambda t: ident.get(int(t), int(t))  # noqa: E731

    rows = []
    for s in series:
        a, b = canon(s["team_a"]), canon(s["team_b"])
        require(a in R and b in R,
                f"series {s['series_id']} has a team with no frozen pre-event rating "
                f"({a} vs {b}) — refusing to score a partial set")
        pe = 1.0 / (1.0 + 10.0 ** (-(R[a]["elo"] - R[b]["elo"]) / scale))
        pg = temper(glicko_expected(R[a]["glicko"], R[a]["rd"], R[b]["glicko"], R[b]["rd"]), temp)
        rows.append({
            "a": R[a]["team"], "b": R[b]["team"],
            "p_elo": series_prob(pe), "p_glicko": series_prob(pg),
            "y": 1.0 if canon(s["winner"]) == a else 0.0,
            "score": f'{s["score_a"]}-{s["score_b"]}',
            "round": s["round"],
        })
    require(len(rows) >= 40, f"expected ~44 scored series, got {len(rows)}")

    y = [r["y"] for r in rows]
    pe = [r["p_elo"] for r in rows]
    pg = [r["p_glicko"] for r in rows]
    coin = [0.5] * len(rows)

    res = {
        "n_series": len(rows),
        "glicko2": {"log_loss": log_loss(pg, y), "brier": brier(pg, y),
                    "accuracy": float(np.mean((np.array(pg) > 0.5) == (np.array(y) > 0.5)))},
        "elo": {"log_loss": log_loss(pe, y), "brier": brier(pe, y),
                "accuracy": float(np.mean((np.array(pe) > 0.5) == (np.array(y) > 0.5)))},
        "coin_flip": {"log_loss": log_loss(coin, y), "brier": brier(coin, y), "accuracy": 0.5},
    }
    res["glicko2"]["beats_coin_flip"] = res["glicko2"]["log_loss"] < res["coin_flip"]["log_loss"]
    res["elo"]["beats_coin_flip"] = res["elo"]["log_loss"] < res["coin_flip"]["log_loss"]

    # The published P(advance) table, scored as 16 binary outcomes.
    advanced = {"TEAM VISION", "Nigma Galaxy", "Team Liquid", "Team Falcons",
                "1w Team", "Team Spirit", "BetBoom Team", "Team Yandex"}
    pub = []
    for line in (ARCHIVE / "ti2026_predictions.md").read_text().splitlines():
        if not line.startswith("| ") or "**" not in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 6 or not cells[0].isdigit():
            continue
        team = cells[1].replace("**", "").replace(" ⚠️", "").strip()
        try:
            p = float(cells[5].replace("**", "").rstrip("%")) / 100.0
        except ValueError:
            continue
        pub.append({"team": team, "p": p, "y": 1.0 if team in advanced else 0.0})
    if len(pub) == 16:
        py = [r["y"] for r in pub]
        pp = [r["p"] for r in pub]
        res["advance_table"] = {
            "n": 16,
            "log_loss": log_loss(pp, py), "brier": brier(pp, py),
            "accuracy": float(np.mean((np.array(pp) > 0.5) == (np.array(py) > 0.5))),
            "coin_flip_log_loss": log_loss([0.5] * 16, py),
            "hits": [r["team"] for r in pub if (r["p"] > 0.5) == (r["y"] > 0.5)],
            "misses": [f'{r["team"]} ({r["p"]:.0%} -> '
                       f'{"advanced" if r["y"] else "out"})'
                       for r in pub if (r["p"] > 0.5) != (r["y"] > 0.5)],
        }

    res["series_detail"] = rows
    (OUTPUT / "groupstage_scored.json").write_text(json.dumps(res, indent=2, default=float))

    console.log(f"  {len(rows)} out-of-sample Bo3 series between the TI 16")
    for k in ("glicko2", "elo", "coin_flip"):
        m = res[k]
        console.log(f"  {k:<10} log-loss {m['log_loss']:.4f}  brier {m['brier']:.4f}  "
                    f"acc {m['accuracy']:.1%}")
    if "advance_table" in res:
        a = res["advance_table"]
        console.log(f"\n  published P(advance) table: {a['accuracy']:.0%} correct "
                    f"({16 - len(a['misses'])}/16), log-loss {a['log_loss']:.4f} "
                    f"vs coin flip {a['coin_flip_log_loss']:.4f}")
        console.log(f"  misses: {a['misses']}")
    console.log(f"[green]wrote[/] {OUTPUT/'groupstage_scored.json'}")


if __name__ == "__main__":
    main()
