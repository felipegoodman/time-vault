from datetime import date, datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Project, ProjectMember, TimeEntry, User
from app.schemas import (
    DailyAnalyticsItem,
    HistoryResponse,
    StartRequest,
    StartResponse,
    TimeEntryOut,
)
from app.security import get_current_user

router = APIRouter(prefix="/api/v1/track", tags=["track"])


def _date_to_start(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


def _date_to_end(d: date) -> datetime:
    return datetime.combine(d, time.max, tzinfo=timezone.utc)


def _target_user_id(current: User, user_id: int | None) -> int:
    if user_id is None or user_id == current.id:
        return current.id
    if not current.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot view another user's time entries",
        )
    return user_id


@router.post("/start", response_model=StartResponse, status_code=status.HTTP_201_CREATED)
async def start_tracking(
    body: StartRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> StartResponse:
    project = await db.execute(select(Project).where(Project.id == body.project_id))
    if project.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )
    membership = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == body.project_id,
            ProjectMember.user_id == user.id,
        )
    )
    if membership.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this project",
        )

    start_time = datetime.now(timezone.utc)
    entry = TimeEntry(
        start_time=start_time,
        user_id=user.id,
        project_id=body.project_id,
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return StartResponse(id=entry.id, start_time=entry.start_time)


@router.put("/{entry_id}/stop", response_model=TimeEntryOut)
async def stop_tracking(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TimeEntry:
    result = await db.execute(
        select(TimeEntry).where(
            TimeEntry.id == entry_id,
            TimeEntry.user_id == user.id,
        )
    )
    entry = result.scalar_one_or_none()
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Time entry not found",
        )
    if entry.end_time is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Time entry already stopped",
        )

    end_time = datetime.now(timezone.utc)
    entry.end_time = end_time
    entry.duration_seconds = int((end_time - entry.start_time).total_seconds())
    await db.commit()
    await db.refresh(entry)
    return entry


@router.get("/history", response_model=HistoryResponse)
async def get_history(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user_id: int | None = None,
    project_id: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> HistoryResponse:
    target_user_id = _target_user_id(user, user_id)
    stmt = select(TimeEntry).where(TimeEntry.user_id == target_user_id)

    if project_id is not None:
        stmt = stmt.where(TimeEntry.project_id == project_id)
    if start_date is not None:
        stmt = stmt.where(TimeEntry.start_time >= _date_to_start(start_date))
    if end_date is not None:
        stmt = stmt.where(TimeEntry.start_time <= _date_to_end(end_date))

    stmt = stmt.order_by(TimeEntry.start_time.desc()).limit(limit).offset(offset)

    result = await db.execute(stmt)
    items = list(result.scalars().all())
    return HistoryResponse(items=items, limit=limit, offset=offset)


@router.get("/analytics/daily", response_model=list[DailyAnalyticsItem])
async def daily_analytics(
    start_date: date = Query(...),
    end_date: date = Query(...),
    user_id: int | None = None,
    project_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[DailyAnalyticsItem]:
    target_user_id = _target_user_id(user, user_id)
    day_bucket = func.time_bucket(
        text("INTERVAL '1 day'"),
        TimeEntry.start_time,
    ).label("day")

    stmt = (
        select(
            day_bucket,
            func.coalesce(func.sum(TimeEntry.duration_seconds), 0).label(
                "total_seconds"
            ),
        )
        .where(TimeEntry.user_id == target_user_id)
        .where(TimeEntry.start_time >= _date_to_start(start_date))
        .where(TimeEntry.start_time <= _date_to_end(end_date))
        .group_by(day_bucket)
        .order_by(day_bucket)
    )
    if project_id is not None:
        stmt = stmt.where(TimeEntry.project_id == project_id)

    result = await db.execute(stmt)
    rows = result.all()
    return [
        DailyAnalyticsItem(day=row.day, total_seconds=int(row.total_seconds))
        for row in rows
    ]
