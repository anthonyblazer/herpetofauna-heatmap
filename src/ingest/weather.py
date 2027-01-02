"""Download hourly historical weather from Open-Meteo, one Parquet file per H3 cell and year.

Files are written Hive-style so DuckDB can query them all at once:
    data/raw/weather/year=2024/cell=85...parquet

The free API has daily limits, so the run is restartable: finished cell-years are skipped,
nearest-to-Heflin cells come first, and the run stops cleanly when its weight budget is used.

Run from the repo root (dry run first):
    python -m src.ingest.weather --grid data/processed/grid_res5.parquet \
        --fine-grid data/processed/grid_res8.parquet --obs data/raw/box_turtle_obs.parquet \
        --out data/raw/weather --start-year 2018 --dry-run
"""
from __future__ import annotations

import argparse
import logging
import time
from collections import deque
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

from src.grid.h3_grid import HABITAT_RES, assign_cells

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
HOURLY_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation",
    "surface_pressure",
    "soil_temperature_0_to_7cm",
    "soil_moisture_0_to_7cm",
]
ARCHIVE_LAG_DAYS = 6      # the archive trails real time by a few days

log = logging.getLogger("ingest.weather")


class RateLimited(RuntimeError):
    """Raised when the API keeps refusing requests, so the run can stop cleanly."""


class WeightWindow:
    """Keeps the request weight spent in the last hour under a cap."""

    def __init__(self, cap: float, window_s: float = 3600, clock=time.monotonic,
                 sleep=time.sleep):
        self.cap, self.window_s = cap, window_s
        self.clock, self.sleep = clock, sleep
        self.events: deque[tuple[float, float]] = deque()

    def wait_for(self, weight: float) -> None:
        """Block until a request of this weight fits under the cap."""
        while True:
            now = self.clock()
            while self.events and now - self.events[0][0] >= self.window_s:
                self.events.popleft()
            used = sum(w for _, w in self.events)
            if not self.events or used + weight <= self.cap:
                return
            wait = self.window_s - (now - self.events[0][0])
            log.info("hourly cap reached; pausing %.0f s", wait)
            self.sleep(max(wait, 1))

    def record(self, weight: float) -> None:
        self.events.append((self.clock(), weight))


def request_weight(n_days: int, n_vars: int = len(HOURLY_VARS), n_locations: int = 1) -> float:
    """Open-Meteo's published weight formula for the free tier (it may change over time)."""
    return n_locations * (n_days / 14) * (n_vars / 10)


def year_range(year: int, today: date | None = None) -> tuple[date, date] | None:
    """First and last date to request for a year, or None if there is nothing available yet."""
    today = today or date.today()
    start = date(year, 1, 1)
    end = min(date(year, 12, 31), today - timedelta(days=ARCHIVE_LAG_DAYS))
    return (start, end) if end >= start else None


def job_path(out_dir: Path, year: int, cell: str) -> Path:
    return out_dir / f"year={year}" / f"cell={cell}.parquet"


def select_cells(coarse: pd.DataFrame, fine: pd.DataFrame,
                 obs: pd.DataFrame | None = None) -> pd.DataFrame:
    """Coarse cells we need weather for: the serving area plus every cell with a sighting."""
    keep = set(fine[f"h3_{HABITAT_RES}"])
    if obs is not None:
        keep |= set(assign_cells(obs, HABITAT_RES))
    out = coarse[coarse["h3"].isin(keep)].sort_values("dist_mi").reset_index(drop=True)
    log.info("cells needed: %d, found in coarse grid: %d", len(keep), len(out))
    return out


def plan_jobs(cells: pd.DataFrame, years: list[int], out_dir: Path,
              today: date | None = None) -> list[dict]:
    """Every cell-year still to download, nearest cells first."""
    jobs = []
    for row in cells.itertuples():
        for year in years:
            span = year_range(year, today)
            if span is None or job_path(out_dir, year, row.h3).exists():
                continue
            jobs.append({"cell": row.h3, "lat": row.lat, "lon": row.lon, "year": year,
                         "start": span[0], "end": span[1]})
    return jobs


def _get_json(params: dict, retries: int = 4) -> dict:
    for attempt in range(retries):
        try:
            resp = requests.get(ARCHIVE_URL, params=params, timeout=120)
        except requests.RequestException as exc:
            log.warning("network error (%s); retrying", exc)
            time.sleep(2 ** attempt)
            continue
        if resp.status_code == 429:
            log.warning("rate limited; waiting 60 s")
            time.sleep(60)
            continue
        if resp.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        if resp.status_code >= 400:
            raise ValueError(f"API rejected the request (HTTP {resp.status_code}): "
                             f"{resp.text[:300]}")
        return resp.json()
    raise RateLimited("the API kept refusing requests; try again later")


def parse_hourly(payload: dict, cell: str) -> pd.DataFrame:
    if "hourly" not in payload:
        raise ValueError(f"no 'hourly' block in response: {str(payload)[:200]}")
    df = pd.DataFrame(payload["hourly"])
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df.insert(0, f"h3_{HABITAT_RES}", cell)
    return df


def validate_weather(df: pd.DataFrame, start: date, end: date) -> None:
    expected = ((end - start).days + 1) * 24
    if len(df) != expected:
        raise ValueError(f"expected {expected} hourly rows, got {len(df)}")
    if df["time"].duplicated().any():
        raise ValueError("duplicate timestamps")
    empty = [c for c in HOURLY_VARS if c not in df.columns or df[c].isna().all()]
    if empty:
        raise ValueError(f"variables with no data: {empty}")


def fetch_job(job: dict, models: str | None = None) -> pd.DataFrame:
    params = {
        "latitude": job["lat"],
        "longitude": job["lon"],
        "start_date": job["start"].isoformat(),
        "end_date": job["end"].isoformat(),
        "hourly": ",".join(HOURLY_VARS),
        "timezone": "GMT",
    }
    if models:
        params["models"] = models
    df = parse_hourly(_get_json(params), job["cell"])
    validate_weather(df, job["start"], job["end"])
    return df


def run(jobs: list[dict], out_dir: Path, max_weight: float, models: str | None = None,
        hourly_cap: float = 4000, pause: float = 2.0) -> int:
    window = WeightWindow(hourly_cap)
    spent, done = 0.0, 0
    for job in jobs:
        n_days = (job["end"] - job["start"]).days + 1
        weight = request_weight(n_days)
        if spent + weight > max_weight:
            log.info("weight budget reached (%.0f of %.0f); stopping", spent, max_weight)
            break
        window.wait_for(weight)
        try:
            df = fetch_job(job, models)
        except RateLimited as exc:
            log.warning("%s; stopping early", exc)
            break
        path = job_path(out_dir, job["year"], job["cell"])
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
        window.record(weight)
        spent += weight
        done += 1
        log.info("saved %s/%s (%d/%d jobs, weight used %.0f)", path.parent.name, path.name,
                 done, len(jobs), spent)
        time.sleep(pause)
    log.info("finished %d jobs this run; %d remain. Re-run the same command to continue.",
             done, len(jobs) - done)
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grid", type=Path, required=True, help="coarse grid parquet")
    parser.add_argument("--fine-grid", type=Path, required=True, help="fine grid parquet")
    parser.add_argument("--obs", type=Path, default=None, help="observations parquet")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--start-year", type=int, required=True)
    parser.add_argument("--end-year", type=int, default=date.today().year)
    parser.add_argument("--max-weight", type=float, default=8000,
                        help="stop after this much estimated API weight (free tier: 10,000/day)")
    parser.add_argument("--hourly-cap", type=float, default=4000,
                        help="max estimated weight per rolling hour (free tier: 5,000/hour)")
    parser.add_argument("--pause", type=float, default=2.0,
                        help="seconds between requests (free tier: 600 weight/minute)")
    parser.add_argument("--models", default=None, help="optional Open-Meteo 'models' value")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    obs = pd.read_parquet(args.obs) if args.obs else None
    cells = select_cells(pd.read_parquet(args.grid), pd.read_parquet(args.fine_grid), obs)
    years = list(range(args.start_year, args.end_year + 1))
    jobs = plan_jobs(cells, years, args.out)

    total = sum(request_weight((j["end"] - j["start"]).days + 1) for j in jobs)
    log.info("%d cell-years to download, estimated weight %.0f (about %.1f days at %.0f/day)",
             len(jobs), total, total / args.max_weight, args.max_weight)
    if obs is not None:
        by_year = pd.to_datetime(obs["observed_on"]).dt.year.value_counts().sort_index()
        log.info("turtle observations by year:\n%s", by_year.to_string())
    if args.dry_run:
        return
    run(jobs, args.out, args.max_weight, args.models, args.hourly_cap, args.pause)


if __name__ == "__main__":
    main()
