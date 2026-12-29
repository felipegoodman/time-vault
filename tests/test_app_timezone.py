from datetime import date, datetime, timezone

import pytest
from fastapi import HTTPException

from app.app_timezone import civil_day_bounds_utc, today_in_app_tz
from app.date_ranges import validate_inclusive_date_range


def test_bogota_civil_day_crosses_utc_midnight() -> None:
    start, end = civil_day_bounds_utc(date(2026, 12, 29))
    assert start == datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 30, 4, 59, 59, 999999, tzinfo=timezone.utc)


def test_today_is_a_civil_date() -> None:
    assert isinstance(today_in_app_tz(), date)


def test_end_date_cannot_be_after_today() -> None:
    today = today_in_app_tz()
    future = date.fromordinal(today.toordinal() + 1)
    with pytest.raises(HTTPException) as raised:
        validate_inclusive_date_range(today, future)
    assert "end_date cannot be after today" in str(raised.value.detail)