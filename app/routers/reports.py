from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.date_ranges import validate_inclusive_date_range
from app.database import get_db
from app.models import Client, Project, TimeEntry, User
from app.schemas import ReportEntryOut
from app.security import require_admin

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])

# A selected calendar span of 366 days runs from local midnight to the
# following local end-of-day, which is just under 367 days of clock time.
MAX_RANGE = timedelta(days=367)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _duration_seconds(entry: TimeEntry) -> int:
    if entry.duration_seconds is not None:
        return max(0, int(entry.duration_seconds))
    if entry.end_time is None:
        return 0
    return max(0, int((entry.end_time - entry.start_time).total_seconds()))


@router.get("/time-entries", response_model=list[ReportEntryOut])
async def time_entry_report(
    start: datetime = Query(...),
    end: datetime = Query(...),
    client_id: int | None = None,
    project_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[ReportEntryOut]:
    start = _as_utc(start)
    end = _as_utc(end)
    validate_inclusive_date_range(start.date(), end.date())
    if end < start:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="end must be on or after start",
        )
    if end - start > MAX_RANGE:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="Date range cannot exceed 366 days",
        )

    stmt = (
        select(TimeEntry, Project.name, Client.name)
        .join(Project, Project.id == TimeEntry.project_id)
        .join(Client, Client.id == Project.client_id)
        .where(TimeEntry.end_time.is_not(None))
        .where(TimeEntry.start_time >= start)
        .where(TimeEntry.start_time <= end)
        .order_by(TimeEntry.start_time.asc(), TimeEntry.id.asc())
    )
    if client_id is not None:
        stmt = stmt.where(Client.id == client_id)
    if project_id is not None:
        stmt = stmt.where(TimeEntry.project_id == project_id)

    result = await db.execute(stmt)
    rows: list[ReportEntryOut] = []
    for entry, project_name, client_name in result.all():
        end_time = entry.end_time
        if end_time is None:
            continue
        rows.append(
            ReportEntryOut(
                id=entry.id,
                description=entry.description,
                project_name=project_name,
                client_name=client_name,
                start_time=entry.start_time,
                end_time=end_time,
                duration_seconds=_duration_seconds(entry),
            )
        )
    return rows
