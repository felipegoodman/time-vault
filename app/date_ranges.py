from datetime import date
from http import HTTPStatus

from fastapi import HTTPException

from app.app_timezone import today_in_app_tz


def unprocessable_date_range(message: str) -> HTTPException:
    return HTTPException(status_code=HTTPStatus.UNPROCESSABLE_ENTITY, detail=message)


def validate_inclusive_date_range(start_date: date, end_date: date) -> None:
    """Inclusive civil-day span in APP_TIMEZONE used by history, analytics, and reports."""
    today = today_in_app_tz()
    if end_date < start_date:
        raise unprocessable_date_range("end_date must be on or after start_date")
    if end_date > today:
        raise unprocessable_date_range("end_date cannot be after today")
    if start_date > today:
        raise unprocessable_date_range("start_date cannot be after today")
