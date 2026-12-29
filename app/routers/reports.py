from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.app_timezone import civil_day_end_utc, civil_day_start_utc
from app.date_ranges import validate_inclusive_date_range
from app.database import get_db
from app.models import Client, Project, TimeEntry, User
from app.schemas import ReportEntryOut
from app.security import require_admin

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])

MAX_RANGE_DAYS = 366


def _duration_seconds(entry: TimeEntry) -> int:
    if entry.duration_seconds is not None:
        return max(0, int(entry.duration_seconds))
    if entry.end_time is None:
        return 0
    return max(0, int((entry.end_time - entry.start_time).total_seconds()))


@router.get("/time-entries", response_model=list[ReportEntryOut])
async def time_entry_report(
    start_date: date = Query(...),
    end_date: date = Query(...),
    client_id: int | None = None,
    project_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[ReportEntryOut]:
    validate_inclusive_date_range(start_date, end_date)
    if (end_date - start_date).days > MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="Date range cannot exceed 366 days",
        )

    start = civil_day_start_utc(start_date)
    end = civil_day_end_utc(end_date)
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
