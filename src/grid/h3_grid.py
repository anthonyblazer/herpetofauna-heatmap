"""H3 grids for the study area: a coarse grid for habitat, a fine grid for radius scoring.

Why two grids: iNaturalist blurs box turtle locations by roughly 20 km, so the habitat model
can only be trusted at coarse resolution (H3 res 5, cells ~16 km across). The 1/5/10 mile
radius views need fine cells (H3 res 8, ~1 km across) for weather and land cover detail.

Run from the repo root:
    python -m src.grid.h3_grid --out-dir data/processed
"""
from __future__ import annotations

import argparse
import logging
import math
from pathlib import Path

import h3
import pandas as pd

EARTH_RADIUS_KM = 6371.0088
MI_TO_KM = 1.609344
HEFLIN_LAT, HEFLIN_LON = 33.649, -85.591
HABITAT_RES = 5        # coarse: matches the ~20 km blur on box turtle records
LOCAL_RES = 8          # fine: used for 1 / 5 / 10 mile radius scoring
RADII_MI = (1, 5, 10)

log = logging.getLogger("grid.h3")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def cells_within_radius(lat: float, lon: float, radius_mi: float, res: int) -> list[str]:
    """All H3 cells at `res` whose centre lies within `radius_mi` of the point."""
    radius_km = radius_mi * MI_TO_KM
    edge_km = h3.average_hexagon_edge_length(res, unit="km")
    # k rings always cover at least ~1.5 * k * edge length in every direction; add a margin
    k = math.ceil(radius_km / (1.5 * edge_km)) + 2
    center = h3.latlng_to_cell(lat, lon, res)
    cells = []
    for cell in h3.grid_disk(center, k):
        clat, clon = h3.cell_to_latlng(cell)
        if haversine_km(lat, lon, clat, clon) <= radius_km:
            cells.append(cell)
    return cells


def assign_cells(df: pd.DataFrame, res: int, lat_col: str = "lat",
                 lon_col: str = "lon") -> pd.Series:
    """H3 cell id for every row of a DataFrame."""
    return pd.Series(
        [h3.latlng_to_cell(la, lo, res) for la, lo in zip(df[lat_col], df[lon_col])],
        index=df.index,
        name=f"h3_{res}",
    )


def build_grid(lat: float, lon: float, radius_mi: float, res: int,
               parent_res: int | None = None) -> pd.DataFrame:
    """One row per cell: id, centre, distance from the study centre, optional parent cell."""
    rows = []
    for cell in cells_within_radius(lat, lon, radius_mi, res):
        clat, clon = h3.cell_to_latlng(cell)
        row = {
            "h3": cell,
            "lat": clat,
            "lon": clon,
            "dist_mi": haversine_km(lat, lon, clat, clon) / MI_TO_KM,
        }
        if parent_res is not None:
            row[f"h3_{parent_res}"] = h3.cell_to_parent(cell, parent_res)
        rows.append(row)
    df = pd.DataFrame(rows)
    if df.empty or df["h3"].duplicated().any():
        raise ValueError("grid is empty or has duplicate cells")
    return df.sort_values("dist_mi").reset_index(drop=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--lat", type=float, default=HEFLIN_LAT)
    parser.add_argument("--lon", type=float, default=HEFLIN_LON)
    parser.add_argument("--habitat-radius-mi", type=float, default=100)
    parser.add_argument("--local-radius-mi", type=float, default=25)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    coarse = build_grid(args.lat, args.lon, args.habitat_radius_mi, HABITAT_RES)
    fine = build_grid(args.lat, args.lon, args.local_radius_mi, LOCAL_RES,
                      parent_res=HABITAT_RES)
    coarse.to_parquet(args.out_dir / f"grid_res{HABITAT_RES}.parquet", index=False)
    fine.to_parquet(args.out_dir / f"grid_res{LOCAL_RES}.parquet", index=False)
    log.info("coarse grid (res %d, %d mi): %d cells",
             HABITAT_RES, args.habitat_radius_mi, len(coarse))
    log.info("fine grid (res %d, %d mi): %d cells", LOCAL_RES, args.local_radius_mi, len(fine))
    for r in RADII_MI:
        n = int((fine["dist_mi"] <= r).sum())
        log.info("  fine cells within %d mi: %d", r, n)
    missing = set(fine[f"h3_{HABITAT_RES}"]) - set(coarse["h3"])
    log.info("fine cells whose coarse parent is outside the coarse grid: %d", len(missing))


if __name__ == "__main__":
    main()
