from contextlib import asynccontextmanager
from datetime import date, datetime, time, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import engine, get_db
from app.models import TimeEntry
from app.schemas import (
    DailyAnalyticsItem,
    HistoryResponse,
    StartRequest,
    StartResponse,
    TimeEntryOut,
)

router = APIRouter(prefix="/api/v1/track", tags=["track"])


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(title="Time Tracker", lifespan=lifespan)
app.include_router(router)


@router.post("/start", response_model=StartResponse, status_code=status.HTTP_201_CREATED)
async def start_tracking(
    body: StartRequest,
    db: AsyncSession = Depends(get_db),
) -> StartResponse:
    start_time = datetime.now(timezone.utc)
    entry = TimeEntry(
        start_time=start_time,
        user_id=body.user_id,
        project_id=body.project_id,
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return StartResponse(id=entry.id, start_time=entry.start_time)


@router.put("/{entry_id}/stop", response_model=TimeEntryOut)
async def stop_tracking(
    entry_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> TimeEntry:
    # SDD stop by id only; no index on id — may scan hypertable chunks.
    result = await db.execute(select(TimeEntry).where(TimeEntry.id == entry_id))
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


def _date_to_start(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


def _date_to_end(d: date) -> datetime:
    return datetime.combine(d, time.max, tzinfo=timezone.utc)


@router.get("/history", response_model=HistoryResponse)
async def get_history(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> HistoryResponse:
    stmt = select(TimeEntry)

    if user_id is not None:
        stmt = stmt.where(TimeEntry.user_id == user_id)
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
    user_id: str = Query(..., max_length=50),
    start_date: date = Query(...),
    end_date: date = Query(...),
    db: AsyncSession = Depends(get_db),
) -> list[DailyAnalyticsItem]:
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
        .where(TimeEntry.user_id == user_id)
        .where(TimeEntry.start_time >= _date_to_start(start_date))
        .where(TimeEntry.start_time <= _date_to_end(end_date))
        .group_by(day_bucket)
        .order_by(day_bucket)
    )

    result = await db.execute(stmt)
    rows = result.all()
    return [
        DailyAnalyticsItem(day=row.day, total_seconds=int(row.total_seconds))
        for row in rows
    ]
