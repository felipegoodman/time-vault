from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import settings


def _load_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(
            f"APP_TIMEZONE is not a valid IANA timezone: {name!r}"
        ) from exc


APP_TIMEZONE_NAME = settings.app_timezone
APP_TIMEZONE = _load_timezone(APP_TIMEZONE_NAME)


def get_app_timezone() -> ZoneInfo:
    return APP_TIMEZONE


def get_app_timezone_name() -> str:
    return APP_TIMEZONE_NAME


def today_in_app_tz() -> date:
    return datetime.now(APP_TIMEZONE).date()


def civil_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Inclusive UTC instants for a civil day in APP_TIMEZONE."""
    start_local = datetime.combine(day, time.min, tzinfo=APP_TIMEZONE)
    next_local = datetime.combine(day + timedelta(days=1), time.min, tzinfo=APP_TIMEZONE)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = next_local.astimezone(timezone.utc) - timedelta(microseconds=1)
    return start_utc, end_utc


def civil_day_start_utc(day: date) -> datetime:
    return civil_day_bounds_utc(day)[0]


def civil_day_end_utc(day: date) -> datetime:
    return civil_day_bounds_utc(day)[1]
