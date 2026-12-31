import pandas as pd

from src.grid.h3_grid import (
    HEFLIN_LAT,
    HEFLIN_LON,
    LOCAL_RES,
    MI_TO_KM,
    assign_cells,
    cells_within_radius,
    haversine_km,
)


def test_haversine_one_degree_of_latitude():
    assert abs(haversine_km(33.0, -85.0, 34.0, -85.0) - 111.2) < 0.5


def test_radius_counts_grow_with_radius():
    counts = [len(cells_within_radius(HEFLIN_LAT, HEFLIN_LON, r, LOCAL_RES)) for r in (1, 5, 10)]
    assert counts[0] < counts[1] < counts[2]


def test_ten_mile_count_matches_area():
    n = len(cells_within_radius(HEFLIN_LAT, HEFLIN_LON, 10, LOCAL_RES))
    assert 900 < n < 1300   # ~813 km2 circle / ~0.74 km2 per res-8 cell


def test_one_mile_count_is_small():
    n = len(cells_within_radius(HEFLIN_LAT, HEFLIN_LON, 1, LOCAL_RES))
    assert 5 <= n <= 20


def test_cell_centres_are_inside_radius():
    from src.grid import h3_grid
    for cell in cells_within_radius(HEFLIN_LAT, HEFLIN_LON, 5, LOCAL_RES):
        lat, lon = h3_grid.h3.cell_to_latlng(cell)
        assert haversine_km(HEFLIN_LAT, HEFLIN_LON, lat, lon) <= 5 * MI_TO_KM


def test_assign_cells_returns_one_id_per_row():
    df = pd.DataFrame({"lat": [HEFLIN_LAT, 33.7], "lon": [HEFLIN_LON, -85.6]})
    cells = assign_cells(df, 5)
    assert len(cells) == 2 and cells.notna().all()
