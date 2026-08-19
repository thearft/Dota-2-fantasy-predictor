"""Shared plumbing: config, paths, response caching, loud assertions.

Hard rules enforced here:
  - No silent imputation. `NULL` + a data_quality flag, never a plausible default.
  - Fail loudly. `require()` raises; it never warns and continues.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli
from rich.console import Console

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
MANUAL = DATA / "manual"
DOCS = ROOT / "docs"
OUTPUT = ROOT / "output"
DB_PATH = DATA / "ti2026.duckdb"

console = Console()


class PipelineError(RuntimeError):
    """Raised whenever an assumption the pipeline rests on turns out to be false."""


def require(condition: bool, message: str) -> None:
    """Assert that survives `python -O`. A failed check stops the pipeline, always."""
    if not condition:
        raise PipelineError(message)


def load_config(path: Path | None = None) -> dict[str, Any]:
    path = path or ROOT / "config.toml"
    require(path.exists(), f"config.toml missing at {path}")
    with open(path, "rb") as fh:
        return tomli.load(fh)


def load_env() -> dict[str, str]:
    """Read .env if present. Absent keys are absent — never substituted."""
    env: dict[str, str] = {}
    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            v = v.strip()
            if v:
                env[k.strip()] = v
    for k in ("OPENDOTA_API_KEY", "STEAM_API_KEY", "LIQUIPEDIA_API_KEY", "STRATZ_TOKEN"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


# ---------------------------------------------------------------- HTTP cache


@dataclass
class CachedResponse:
    body: str
    from_cache: bool


def _cache_key(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:32]


def cached_get(
    url: str,
    *,
    user_agent: str,
    subdir: str,
    timeout: float = 120.0,
    min_interval_s: float = 0.0,
    _last_call: dict[str, float] = {},
) -> CachedResponse:
    """GET with on-disk caching keyed by full URL.

    Re-running the pipeline must not re-hit the API (Phase 1 requirement), and
    Liquipedia's ToU requires caching rather than re-requesting identical data.
    """
    import httpx

    cache_dir = RAW / subdir
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{_cache_key(url)}.json"
    meta_file = cache_dir / f"{_cache_key(url)}.url.txt"

    if cache_file.exists():
        return CachedResponse(cache_file.read_text(), from_cache=True)

    if min_interval_s > 0:
        elapsed = time.monotonic() - _last_call.get(subdir, 0.0)
        if elapsed < min_interval_s:
            time.sleep(min_interval_s - elapsed)

    resp = httpx.get(url, headers={"User-Agent": user_agent}, timeout=timeout, follow_redirects=True)
    _last_call[subdir] = time.monotonic()
    require(
        resp.status_code == 200,
        f"HTTP {resp.status_code} for {url[:200]} — refusing to continue with a partial dataset",
    )
    cache_file.write_text(resp.text)
    meta_file.write_text(url)
    return CachedResponse(resp.text, from_cache=False)


def opendota_explorer(sql: str, cfg: dict, env: dict, *, label: str) -> list[dict]:
    """Run a raw-SQL query against OpenDota /explorer and return rows.

    Raises if the endpoint reports an error or returns zero rows — an empty result
    is a broken assumption, not an acceptable outcome.
    """
    import urllib.parse

    od = cfg["opendota"]
    url = f"{od['base_url']}/explorer?sql={urllib.parse.quote(sql)}"
    if env.get("OPENDOTA_API_KEY"):
        url += f"&api_key={env['OPENDOTA_API_KEY']}"

    resp = cached_get(
        url,
        user_agent=od["user_agent"],
        subdir="opendota_explorer",
        timeout=od["explorer_timeout_s"],
    )
    payload = json.loads(resp.body)
    require(
        not payload.get("err"),
        f"OpenDota explorer error for '{label}': {payload.get('err')}",
    )
    rows = payload.get("rows")
    require(rows is not None, f"OpenDota explorer returned no 'rows' key for '{label}'")
    require(len(rows) > 0, f"OpenDota explorer returned 0 rows for '{label}' — assumption broken")
    console.log(
        f"[cyan]explorer[/] {label}: {len(rows):,} rows"
        + (" [dim](cached)[/]" if resp.from_cache else "")
    )
    return rows
