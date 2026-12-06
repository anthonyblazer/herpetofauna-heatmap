import pandas as pd
import pytest

from src.ingest.inaturalist import (
    REQUIRED_COLUMNS,
    clean,
    exclude_genus,
    parse_observation,
    validate,
)


def make_row(**overrides):
    row = {
        "id": 1, "observed_on": "2024-05-01", "time_observed_at": None,
        "lat": 33.6, "lon": -85.6, "obscured": True, "geoprivacy": None,
        "taxon_geoprivacy": "obscured", "positional_accuracy": None,
        "public_positional_accuracy": 25000, "taxon_name": "Terrapene carolina",
        "quality_grade": "research",
    }
    row.update(overrides)
    return row


def test_parse_observation_extracts_fields():
    obs = {"id": 7, "location": "33.5,-85.5", "obscured": True,
           "observed_on": "2024-05-01", "taxon": {"name": "Terrapene carolina"}}
    row = parse_observation(obs)
    assert row["lat"] == 33.5 and row["lon"] == -85.5
    assert row["obscured"] is True and row["taxon_name"] == "Terrapene carolina"


def test_parse_observation_without_location_returns_none():
    assert parse_observation({"id": 7, "location": None}) is None


def test_clean_removes_duplicates_and_missing_dates():
    df = pd.DataFrame([make_row(id=1), make_row(id=1), make_row(id=2, observed_on=None)],
                      columns=REQUIRED_COLUMNS)
    assert len(clean(df)) == 1


def test_validate_rejects_empty():
    with pytest.raises(ValueError):
        validate(pd.DataFrame(columns=REQUIRED_COLUMNS))


def test_validate_rejects_bad_coordinates():
    with pytest.raises(ValueError):
        validate(pd.DataFrame([make_row(lat=123.0)], columns=REQUIRED_COLUMNS))


def test_validate_accepts_good_data():
    validate(pd.DataFrame([make_row()], columns=REQUIRED_COLUMNS))


def test_exclude_genus_removes_focal_species():
    df = pd.DataFrame(
        [make_row(id=1, taxon_name="Terrapene carolina"),
         make_row(id=2, taxon_name="Anolis carolinensis"),
         make_row(id=3, taxon_name=None)],
        columns=REQUIRED_COLUMNS,
    )
    out = exclude_genus(df, "Terrapene")
    assert sorted(out["id"]) == [2, 3]
