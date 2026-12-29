from datetime import datetime, timezone
from http import HTTPStatus

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.database import get_db
from app.models import Client, Project, ProjectMember, TimeEntry, User
from app.schemas import MemberAdd, ProjectCreate, ProjectOut, ProjectUpdate, UserOut
from app.security import get_current_user, require_admin

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=HTTPStatus.CONFLICT, detail=detail)


async def _get_client(db: AsyncSession, client_id: int) -> Client:
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if client is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Client not found")
    return client


async def _require_assignable_client(db: AsyncSession, client_id: int) -> Client:
    client = await _get_client(db, client_id)
    if client.archived_at is not None:
        raise _conflict("Client is archived")
    return client


async def _load_project(db: AsyncSession, project_id: int) -> Project:
    result = await db.execute(
        select(Project)
        .options(joinedload(Project.client))
        .where(Project.id == project_id)
    )
    project = result.unique().scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Project not found")
    return project


async def _projects_with_entries(
    db: AsyncSession, project_ids: list[int]
) -> set[int]:
    if not project_ids:
        return set()
    result = await db.execute(
        select(TimeEntry.project_id)
        .where(TimeEntry.project_id.in_(project_ids))
        .distinct()
    )
    return set(result.scalars().all())


def _project_out(project: Project, has_time_entries: bool) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        name=project.name,
        description=project.description,
        client_id=project.client_id,
        client_name=project.client.name,
        archived_at=project.archived_at,
        has_time_entries=has_time_entries,
    )


async def _one_project_out(db: AsyncSession, project: Project) -> ProjectOut:
    has_entries = project.id in await _projects_with_entries(db, [project.id])
    return _project_out(project, has_entries)


async def _active_project_name_taken(
    db: AsyncSession,
    client_id: int,
    name: str,
    project_id: int | None = None,
) -> bool:
    stmt = select(Project.id).where(
        Project.client_id == client_id,
        Project.name == name,
        Project.archived_at.is_(None),
    )
    if project_id is not None:
        stmt = stmt.where(Project.id != project_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none() is not None


async def _require_member_or_admin(
    db: AsyncSession, project_id: int, user: User
) -> Project:
    project = await _load_project(db, project_id)
    if user.is_admin:
        return project
    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user.id,
        )
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=HTTPStatus.FORBIDDEN,
            detail="Not a member of this project",
        )
    return project


@router.get("", response_model=list[ProjectOut])
async def list_projects(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    include_archived: bool = Query(False),
) -> list[ProjectOut]:
    if user.is_admin:
        stmt = select(Project).options(joinedload(Project.client))
    else:
        stmt = (
            select(Project)
            .options(joinedload(Project.client))
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id)
        )
    if not include_archived:
        stmt = stmt.where(Project.archived_at.is_(None))
    result = await db.execute(stmt.order_by(Project.name))
    projects = list(result.unique().scalars().all())
    with_entries = await _projects_with_entries(db, [project.id for project in projects])
    return [
        _project_out(project, project.id in with_entries) for project in projects
    ]


@router.post("", response_model=ProjectOut, status_code=HTTPStatus.CREATED)
async def create_project(
    body: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ProjectOut:
    await _require_assignable_client(db, body.client_id)
    if await _active_project_name_taken(db, body.client_id, body.name):
        raise _conflict("Project name already exists")
    project = Project(
        name=body.name,
        description=body.description,
        client_id=body.client_id,
    )
    db.add(project)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _conflict("Project name already exists") from None
    return await _one_project_out(db, await _load_project(db, project.id))


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ProjectOut:
    project = await _load_project(db, project_id)
    changes = body.model_dump(exclude_unset=True)
    next_client_id = project.client_id
    if "client_id" in changes and changes["client_id"] is not None:
        if changes["client_id"] != project.client_id:
            await _require_assignable_client(db, changes["client_id"])
        next_client_id = changes["client_id"]
        project.client_id = next_client_id
    if "name" in changes and changes["name"] is not None:
        project.name = changes["name"]
    if "description" in changes:
        project.description = changes["description"]
    try:
        if project.archived_at is None and await _active_project_name_taken(
            db, next_client_id, project.name, project.id
        ):
            raise _conflict("Project name already exists")
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _conflict("Project name already exists") from None
    return await _one_project_out(db, await _load_project(db, project.id))


@router.post("/{project_id}/archive", response_model=ProjectOut)
async def archive_project(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ProjectOut:
    project = await _load_project(db, project_id)
    if project.archived_at is None:
        project.archived_at = datetime.now(timezone.utc)
        await db.commit()
    return await _one_project_out(db, await _load_project(db, project.id))


@router.post("/{project_id}/restore", response_model=ProjectOut)
async def restore_project(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ProjectOut:
    project = await _load_project(db, project_id)
    if project.archived_at is not None:
        if await _active_project_name_taken(
            db, project.client_id, project.name, project.id
        ):
            raise _conflict("Project name already exists")
        project.archived_at = None
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise _conflict("Project name already exists") from None
    return await _one_project_out(db, await _load_project(db, project.id))


@router.delete("/{project_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_project(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    project = await _load_project(db, project_id)
    if project.id in await _projects_with_entries(db, [project.id]):
        raise _conflict("Project has time entries")
    await db.delete(project)
    await db.commit()
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.get("/{project_id}/members", response_model=list[UserOut])
async def list_members(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[User]:
    await _require_member_or_admin(db, project_id, user)
    result = await db.execute(
        select(User)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project_id)
        .order_by(User.email)
    )
    return list(result.scalars().all())


@router.post(
    "/{project_id}/members",
    response_model=UserOut,
    status_code=HTTPStatus.CREATED,
)
async def add_member(
    project_id: int,
    body: MemberAdd,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> User:
    await _load_project(db, project_id)
    result = await db.execute(select(User).where(User.id == body.user_id))
    member_user = result.scalar_one_or_none()
    if member_user is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="User not found")
    db.add(ProjectMember(project_id=project_id, user_id=body.user_id))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _conflict("User is already a member") from None
    return member_user


@router.delete(
    "/{project_id}/members/{user_id}",
    status_code=HTTPStatus.NO_CONTENT,
)
async def remove_member(
    project_id: int,
    user_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> None:
    await _load_project(db, project_id)
    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Member not found")
    await db.delete(membership)
    await db.commit()
