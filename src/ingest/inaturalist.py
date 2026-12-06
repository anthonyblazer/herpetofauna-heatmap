"""Download iNaturalist observations for a taxon around a point and save them as Parquet.

Run from the repo root:
    python -m src.ingest.inaturalist --taxon "Terrapene carolina" \
        --out data/raw/box_turtle_obs.parquet

Target group (all reptiles and amphibians except the focal genus):
    python -m src.ingest.inaturalist --taxon-id 26036,20978 --exclude-genus Terrapene \
        --out data/raw/herp_target_group.parquet
"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import pandas as pd
import requests

API_URL = "https://api.inaturalist.org/v1/observations"
HEFLIN_LAT, HEFLIN_LON = 33.649, -85.591
MI_TO_KM = 1.609344
PAGE_SIZE = 200

REQUIRED_COLUMNS = [
    "id", "observed_on", "time_observed_at", "lat", "lon", "obscured",
    "geoprivacy", "taxon_geoprivacy", "positional_accuracy",
    "public_positional_accuracy", "taxon_name", "quality_grade",
]

log = logging.getLogger("ingest.inaturalist")


def _get_json(params: dict, retries: int = 5) -> dict:
    """GET with exponential backoff on network errors, rate limits, and server errors."""
    for attempt in range(retries):
        try:
            resp = requests.get(API_URL, params=params, timeout=60)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise requests.HTTPError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            wait = 2 ** attempt
            log.warning("API error (%s); retry %d/%d in %ds", exc, attempt + 1, retries, wait)
            time.sleep(wait)
    raise RuntimeError("iNaturalist API failed after all retries")


def parse_observation(obs: dict) -> dict | None:
    """Flatten one API result into a row. Returns None if it has no coordinates."""
    location = obs.get("location")
    if not location:
        return None
    lat, lon = (float(v) for v in location.split(","))
    taxon = obs.get("taxon") or {}
    return {
        "id": obs["id"],
        "observed_on": obs.get("observed_on"),
        "time_observed_at": obs.get("time_observed_at"),
        "lat": lat,
        "lon": lon,
        "obscured": bool(obs.get("obscured", False)),
        "geoprivacy": obs.get("geoprivacy"),
        "taxon_geoprivacy": obs.get("taxon_geoprivacy"),
        "positional_accuracy": obs.get("positional_accuracy"),
        "public_positional_accuracy": obs.get("public_positional_accuracy"),
        "taxon_name": taxon.get("name"),
        "quality_grade": obs.get("quality_grade"),
    }


def fetch_observations(taxon: str | None, lat: float, lon: float, radius_mi: float,
                       max_rows: int | None = None, pause: float = 1.0,
                       taxon_id: str | None = None) -> pd.DataFrame:
    """Page through the API (oldest first, by id) and return one DataFrame."""
    rows: list[dict] = []
    last_id = 0
    while max_rows is None or len(rows) < max_rows:
        params = {
            "quality_grade": "research",
            "captive": "false",          # wild observations only
            "lat": lat,
            "lng": lon,
            "radius": radius_mi * MI_TO_KM,
            "per_page": PAGE_SIZE,
            "order_by": "id",
            "order": "asc",
            "id_above": last_id,
        }
        if taxon:
            params["taxon_name"] = taxon
        if taxon_id:
            params["taxon_id"] = taxon_id
        results = _get_json(params).get("results", [])
        if not results:
            break
        rows.extend(r for r in map(parse_observation, results) if r is not None)
        last_id = results[-1]["id"]
        log.info("downloaded %d rows so far", len(rows))
        time.sleep(pause)                # be polite to the API
    return pd.DataFrame(rows, columns=REQUIRED_COLUMNS)


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Drop duplicates and rows we cannot use, logging the count after every step."""
    log.info("raw rows: %d", len(df))
    df = df.drop_duplicates(subset="id")
    log.info("after removing duplicate ids: %d", len(df))
    df = df.dropna(subset=["observed_on"])     # a date is required to join weather
    log.info("after dropping rows with no observation date: %d", len(df))
    log.info("obscured records kept: %d (flagged in the 'obscured' column)",
             int(df["obscured"].sum()))
    return df.reset_index(drop=True)


def exclude_genus(df: pd.DataFrame, genus: str) -> pd.DataFrame:
    """Remove rows whose taxon name starts with the given genus (e.g. the focal species)."""
    keep = ~df["taxon_name"].fillna("").str.startswith(genus)
    log.info("after excluding genus %s: %d (removed %d)", genus, int(keep.sum()),
             int((~keep).sum()))
    return df[keep].reset_index(drop=True)


def validate(df: pd.DataFrame) -> None:
    """Fail loudly on bad data instead of letting it surface later."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"missing columns: {missing}")
    if df.empty:
        raise ValueError("no rows after cleaning; refusing to write an empty file")
    if df["id"].duplicated().any():
        raise ValueError("duplicate observation ids found")
    if df[["id", "lat", "lon"]].isna().any().any():
        raise ValueError("null id/lat/lon found")
    if not df["lat"].between(-90, 90).all() or not df["lon"].between(-180, 180).all():
        raise ValueError("coordinates out of range")


def run(taxon: str | None, out: Path, lat: float = HEFLIN_LAT, lon: float = HEFLIN_LON,
        radius_mi: float = 100, max_rows: int | None = None, taxon_id: str | None = None,
        exclude: str | None = None) -> pd.DataFrame:
    if not taxon and not taxon_id:
        raise ValueError("provide a taxon name or taxon id")
    df = clean(fetch_observations(taxon, lat, lon, radius_mi, max_rows, taxon_id=taxon_id))
    if exclude:
        df = exclude_genus(df, exclude)
    validate(df)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    log.info("saved %d rows to %s", len(df), out)
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--taxon", default=None, help="taxon name, e.g. 'Terrapene carolina'")
    parser.add_argument("--taxon-id", default=None, help="comma-separated iNaturalist taxon ids")
    parser.add_argument("--exclude-genus", default=None, help="drop rows from this genus")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--lat", type=float, default=HEFLIN_LAT)
    parser.add_argument("--lon", type=float, default=HEFLIN_LON)
    parser.add_argument("--radius-mi", type=float, default=100)
    parser.add_argument("--max-rows", type=int, default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(args.taxon, args.out, args.lat, args.lon, args.radius_mi, args.max_rows,
        args.taxon_id, args.exclude_genus)


if __name__ == "__main__":
    main()
