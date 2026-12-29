from datetime import date, datetime, time, timedelta, timezone
from http import HTTPStatus

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.date_ranges import validate_inclusive_date_range
from app.database import get_db
from app.models import Project, ProjectMember, TimeEntry, User
from app.realtime import hub
from app.schemas import (
    AnalyticsItem,
    DailyAnalyticsItem,
    EntryCreate,
    EntryPatch,
    HistoryResponse,
    StartRequest,
    StartResponse,
    StopRequest,
    TimeEntryOut,
)
from app.security import get_current_user

router = APIRouter(prefix="/api/v1/track", tags=["track"])


def _date_to_start(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


def _date_to_end(d: date) -> datetime:
    return datetime.combine(d, time.max, tzinfo=timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _span_seconds(start: datetime, end: datetime) -> int:
    return int((end - start).total_seconds())


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status_code=HTTPStatus.UNPROCESSABLE_ENTITY, detail=message)


def _target_user_id(current: User, user_id: int | None) -> int:
    if user_id is None or user_id == current.id:
        return current.id
    if not current.is_admin:
        raise HTTPException(
            status_code=HTTPStatus.FORBIDDEN,
            detail="Cannot view another user's time entries",
        )
    return user_id


async def _require_member(db: AsyncSession, project_id: int, user: User) -> Project:
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Project not found")
    membership = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user.id,
        )
    )
    if membership.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=HTTPStatus.FORBIDDEN,
            detail="Not a member of this project",
        )
    return project


def _reject_archived(project: Project) -> None:
    if project.archived_at is not None:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail="Project is archived",
        )


async def _get_entry(db: AsyncSession, entry_id: int) -> TimeEntry | None:
    result = await db.execute(select(TimeEntry).where(TimeEntry.id == entry_id))
    return result.scalars().first()


def _require_editor(entry: TimeEntry, user: User) -> None:
    if entry.user_id != user.id and not user.is_admin:
        raise HTTPException(
            status_code=HTTPStatus.FORBIDDEN,
            detail="Cannot edit this time entry",
        )


async def _emit(event: str, entry: TimeEntry) -> None:
    await hub.publish(event, entry, entry.user_id)


async def _replace_start(
    db: AsyncSession,
    entry: TimeEntry,
    start_time: datetime,
    end_time: datetime | None,
    duration_seconds: int | None,
    description: str | None,
) -> TimeEntry:
    # start_time is the hypertable partition column, so a change is delete+insert.
    if entry.start_time == start_time:
        entry.end_time = end_time
        entry.duration_seconds = duration_seconds
        entry.description = description
        await db.commit()
        await db.refresh(entry)
        return entry

    replacement = TimeEntry(
        id=entry.id,
        start_time=start_time,
        end_time=end_time,
        duration_seconds=duration_seconds,
        description=description,
        user_id=entry.user_id,
        project_id=entry.project_id,
    )
    await db.delete(entry)
    await db.flush()
    db.add(replacement)
    await db.commit()
    await db.refresh(replacement)
    return replacement


@router.post("/start", response_model=StartResponse, status_code=HTTPStatus.CREATED)
async def start_tracking(
    body: StartRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> StartResponse:
    project = await _require_member(db, body.project_id, user)
    _reject_archived(project)
    open_entry = await db.execute(
        select(TimeEntry.id).where(
            TimeEntry.user_id == user.id,
            TimeEntry.end_time.is_(None),
        )
    )
    if open_entry.first() is not None:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail="Time entry already open",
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
    await _emit("ENTRY_STARTED", entry)
    return StartResponse(id=entry.id, start_time=entry.start_time)


@router.get(
    "/active",
    response_model=TimeEntryOut,
    responses={HTTPStatus.NO_CONTENT: {"description": "No open entry"}},
)
async def get_active(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TimeEntry | Response:
    result = await db.execute(
        select(TimeEntry)
        .where(TimeEntry.user_id == user.id, TimeEntry.end_time.is_(None))
        .order_by(TimeEntry.start_time.desc(), TimeEntry.id.desc())
        .limit(1)
    )
    entry = result.scalars().first()
    if entry is None:
        return Response(status_code=HTTPStatus.NO_CONTENT)
    return entry


@router.post("/entries", response_model=TimeEntryOut, status_code=HTTPStatus.CREATED)
async def create_entry(
    body: EntryCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TimeEntry:
    has_duration = body.duration_seconds is not None
    has_end = body.end_time is not None
    if has_duration and has_end:
        raise _unprocessable("Send duration_seconds or end_time, not both")
    if not has_duration and not has_end:
        raise _unprocessable("Send duration_seconds or end_time")

    start_time = _as_utc(body.start_time)
    if has_duration:
        if body.duration_seconds is None or body.duration_seconds < 1:
            raise _unprocessable("duration_seconds must be >= 1")
        duration_seconds = body.duration_seconds
        end_time = start_time + timedelta(seconds=duration_seconds)
    else:
        end_time = _as_utc(body.end_time) if body.end_time is not None else None
        if end_time is None or end_time <= start_time:
            raise _unprocessable("end_time must be after start_time")
        duration_seconds = _span_seconds(start_time, end_time)

    project = await _require_member(db, body.project_id, user)
    _reject_archived(project)
    entry = TimeEntry(
        start_time=start_time,
        end_time=end_time,
        duration_seconds=duration_seconds,
        description=body.description,
        user_id=user.id,
        project_id=body.project_id,
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    await _emit("ENTRY_CREATED", entry)
    return entry


@router.patch("/entries/{entry_id}", response_model=TimeEntryOut)
async def update_entry(
    entry_id: int,
    body: EntryPatch,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TimeEntry:
    entry = await _get_entry(db, entry_id)
    if entry is None:
        raise HTTPException(
            status_code=HTTPStatus.NOT_FOUND,
            detail="Time entry not found",
        )
    _require_editor(entry, user)

    fields = body.model_fields_set
    interval_fields = fields & {"start_time", "end_time", "duration_seconds"}
    description = body.description if "description" in fields else entry.description

    if entry.end_time is None:
        if interval_fields:
            raise HTTPException(
                status_code=HTTPStatus.CONFLICT,
                detail="Open entry only accepts a description change",
            )
        entry.description = description
        await db.commit()
        await db.refresh(entry)
        await _emit("ENTRY_UPDATED", entry)
        return entry

    start_time = _as_utc(body.start_time) if "start_time" in fields and body.start_time else entry.start_time
    sent_end = "end_time" in fields
    sent_duration = "duration_seconds" in fields

    if sent_duration and not sent_end:
        if body.duration_seconds is None or body.duration_seconds < 1:
            raise _unprocessable("duration_seconds must be >= 1")
        duration_seconds = body.duration_seconds
        end_time = start_time + timedelta(seconds=duration_seconds)
    elif sent_end and not sent_duration:
        if body.end_time is None:
            raise _unprocessable("end_time must be after start_time")
        end_time = _as_utc(body.end_time)
        if end_time <= start_time:
            raise _unprocessable("end_time must be after start_time")
        duration_seconds = _span_seconds(start_time, end_time)
        if duration_seconds < 1:
            raise _unprocessable("duration_seconds must be >= 1")
    elif sent_end and sent_duration:
        if body.end_time is None or body.duration_seconds is None:
            raise _unprocessable("end_time and duration_seconds must agree")
        end_time = _as_utc(body.end_time)
        if end_time <= start_time or body.duration_seconds < 1:
            raise _unprocessable("end_time must be after start_time")
        if body.duration_seconds != _span_seconds(start_time, end_time):
            raise _unprocessable("duration_seconds does not match start_time and end_time")
        duration_seconds = body.duration_seconds
    elif "start_time" in fields:
        if entry.duration_seconds is None or entry.duration_seconds < 1:
            raise _unprocessable("duration_seconds must be >= 1")
        duration_seconds = entry.duration_seconds
        end_time = start_time + timedelta(seconds=duration_seconds)
    else:
        end_time = entry.end_time
        duration_seconds = entry.duration_seconds

    saved = await _replace_start(
        db, entry, start_time, end_time, duration_seconds, description
    )
    await _emit("ENTRY_UPDATED", saved)
    return saved


@router.delete("/entries/{entry_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_entry(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    entry = await _get_entry(db, entry_id)
    if entry is None:
        raise HTTPException(
            status_code=HTTPStatus.NOT_FOUND,
            detail="Time entry not found",
        )
    _require_editor(entry, user)
    owner_id = entry.user_id
    snapshot = TimeEntryOut.model_validate(entry)
    await db.delete(entry)
    await db.commit()
    await hub.publish("ENTRY_DELETED", snapshot, owner_id)


@router.put("/{entry_id}/stop", response_model=TimeEntryOut)
async def stop_tracking(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    body: StopRequest | None = Body(default=None),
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
            status_code=HTTPStatus.NOT_FOUND,
            detail="Time entry not found",
        )
    if entry.end_time is not None:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail="Time entry already stopped",
        )

    end_time = datetime.now(timezone.utc)
    entry.end_time = end_time
    entry.duration_seconds = _span_seconds(entry.start_time, end_time)
    if body is not None and "description" in body.model_fields_set:
        entry.description = body.description
    await db.commit()
    await db.refresh(entry)
    await _emit("ENTRY_STOPPED", entry)
    return entry


@router.get("/history", response_model=HistoryResponse)
async def get_history(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    user_id: int | None = None,
    project_id: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> HistoryResponse:
    if start_date is not None and end_date is not None:
        validate_inclusive_date_range(start_date, end_date)
    elif end_date is not None and end_date > date.today():
        raise _unprocessable("end_date cannot be after today")

    target_user_id = _target_user_id(user, user_id)
    stmt = select(TimeEntry).where(TimeEntry.user_id == target_user_id)

    if project_id is not None:
        stmt = stmt.where(TimeEntry.project_id == project_id)
    if start_date is not None:
        stmt = stmt.where(TimeEntry.start_time >= _date_to_start(start_date))
    if end_date is not None:
        stmt = stmt.where(TimeEntry.start_time <= _date_to_end(end_date))

    offset = (page - 1) * page_size
    stmt = stmt.order_by(TimeEntry.start_time.desc()).limit(page_size).offset(offset)

    result = await db.execute(stmt)
    items = list(result.scalars().all())
    return HistoryResponse(items=items, page=page, page_size=page_size)


@router.get("/analytics", response_model=list[AnalyticsItem])
async def analytics(
    start_date: date = Query(...),
    end_date: date = Query(...),
    user_id: list[int] | None = Query(default=None),
    project_id: list[int] | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[AnalyticsItem]:
    validate_inclusive_date_range(start_date, end_date)

    day_bucket = func.time_bucket(
        text("INTERVAL '1 day'"),
        TimeEntry.start_time,
    ).label("day")
    stmt = (
        select(
            day_bucket,
            TimeEntry.project_id,
            TimeEntry.user_id,
            func.coalesce(func.sum(TimeEntry.duration_seconds), 0).label("total_seconds"),
        )
        .where(TimeEntry.duration_seconds.is_not(None))
        .where(TimeEntry.start_time >= _date_to_start(start_date))
        .where(TimeEntry.start_time <= _date_to_end(end_date))
        .group_by(day_bucket, TimeEntry.project_id, TimeEntry.user_id)
        .order_by(day_bucket, TimeEntry.project_id, TimeEntry.user_id)
    )
    if user.is_admin:
        if user_id:
            stmt = stmt.where(TimeEntry.user_id.in_(user_id))
    else:
        stmt = stmt.where(TimeEntry.user_id == user.id)
    if project_id:
        stmt = stmt.where(TimeEntry.project_id.in_(project_id))

    result = await db.execute(stmt)
    rows = []
    for row in result.all():
        day_value = row.day.date() if isinstance(row.day, datetime) else row.day
        rows.append(
            AnalyticsItem(
                day=day_value,
                project_id=row.project_id,
                user_id=row.user_id,
                total_seconds=int(row.total_seconds),
            )
        )
    return rows


@router.get("/analytics/daily", response_model=list[DailyAnalyticsItem])
async def daily_analytics(
    start_date: date = Query(...),
    end_date: date = Query(...),
    user_id: int | None = None,
    project_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[DailyAnalyticsItem]:
    validate_inclusive_date_range(start_date, end_date)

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
