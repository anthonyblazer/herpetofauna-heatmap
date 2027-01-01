from datetime import date

import pandas as pd
import pytest

from src.ingest.weather import (
    HOURLY_VARS,
    job_path,
    parse_hourly,
    plan_jobs,
    request_weight,
    validate_weather,
    year_range,
)


def test_request_weight_full_year():
    expected = 365 / 14 * len(HOURLY_VARS) / 10
    assert abs(request_weight(365) - expected) < 1e-9


def test_year_range_caps_current_year_and_skips_future():
    today = date(2026, 12, 30)
    assert year_range(2024, today) == (date(2024, 1, 1), date(2024, 12, 31))
    assert year_range(2026, today) == (date(2026, 1, 1), date(2026, 12, 24))
    assert year_range(2027, today) is None


def test_plan_jobs_skips_existing_and_orders_nearest_first(tmp_path):
    cells = pd.DataFrame({"h3": ["a", "b"], "lat": [1.0, 2.0], "lon": [3.0, 4.0],
                          "dist_mi": [1.0, 5.0]})
    path = job_path(tmp_path, 2024, "a")
    path.parent.mkdir(parents=True)
    path.write_text("done")
    jobs = plan_jobs(cells, [2024, 2025], tmp_path, today=date(2026, 12, 30))
    assert [(j["cell"], j["year"]) for j in jobs] == [("a", 2025), ("b", 2024), ("b", 2025)]


def test_parse_hourly_builds_utc_timestamps():
    payload = {"hourly": {"time": ["2024-01-01T00:00", "2024-01-01T01:00"],
                          "temperature_2m": [1.0, 2.0]}}
    df = parse_hourly(payload, "cell1")
    assert list(df.columns) == ["h3_5", "time", "temperature_2m"]
    assert str(df["time"].dt.tz) == "UTC"


def test_parse_hourly_rejects_error_payload():
    with pytest.raises(ValueError):
        parse_hourly({"error": True, "reason": "bad variable"}, "cell1")


def test_validate_weather_rejects_wrong_row_count():
    df = parse_hourly({"hourly": {"time": ["2024-01-01T00:00"], "temperature_2m": [1.0]}}, "c")
    with pytest.raises(ValueError):
        validate_weather(df, date(2024, 1, 1), date(2024, 1, 1))
