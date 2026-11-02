from datetime import datetime, timezone
from http import HTTPStatus

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Client, Project, ProjectMember, User
from app.schemas import ClientCreate, ClientOut, ClientUpdate
from app.security import get_current_user, require_admin

router = APIRouter(prefix="/api/v1/clients", tags=["clients"])


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=HTTPStatus.CONFLICT, detail=detail)


async def _get_client(db: AsyncSession, client_id: int) -> Client:
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if client is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Client not found")
    return client


async def _project_counts(db: AsyncSession, client_ids: list[int]) -> dict[int, int]:
    if not client_ids:
        return {}
    result = await db.execute(
        select(Project.client_id, func.count())
        .where(Project.client_id.in_(client_ids))
        .group_by(Project.client_id)
    )
    return {client_id: int(count) for client_id, count in result.all()}


def _client_out(client: Client, project_count: int) -> ClientOut:
    return ClientOut(
        id=client.id,
        name=client.name,
        description=client.description,
        archived_at=client.archived_at,
        project_count=project_count,
    )


async def _active_name_taken(
    db: AsyncSession, name: str, client_id: int | None = None
) -> bool:
    stmt = select(Client.id).where(
        Client.name == name,
        Client.archived_at.is_(None),
    )
    if client_id is not None:
        stmt = stmt.where(Client.id != client_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none() is not None


async def _out(db: AsyncSession, client: Client) -> ClientOut:
    counts = await _project_counts(db, [client.id])
    return _client_out(client, counts.get(client.id, 0))


@router.get("", response_model=list[ClientOut])
async def list_clients(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    include_archived: bool = Query(False),
) -> list[ClientOut]:
    if user.is_admin:
        stmt = select(Client)
    else:
        stmt = (
            select(Client)
            .join(Project, Project.client_id == Client.id)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id)
            .distinct()
        )
    if not include_archived:
        stmt = stmt.where(Client.archived_at.is_(None))
    result = await db.execute(stmt.order_by(Client.name))
    clients = list(result.scalars().all())
    counts = await _project_counts(db, [client.id for client in clients])
    return [_client_out(client, counts.get(client.id, 0)) for client in clients]


@router.post("", response_model=ClientOut, status_code=HTTPStatus.CREATED)
async def create_client(
    body: ClientCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ClientOut:
    if await _active_name_taken(db, body.name):
        raise _conflict("Client name already exists")
    client = Client(name=body.name, description=body.description)
    db.add(client)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _conflict("Client name already exists") from None
    await db.refresh(client)
    return _client_out(client, 0)


@router.patch("/{client_id}", response_model=ClientOut)
async def update_client(
    client_id: int,
    body: ClientUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ClientOut:
    client = await _get_client(db, client_id)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is not None:
        if client.archived_at is None and await _active_name_taken(
            db, changes["name"], client.id
        ):
            raise _conflict("Client name already exists")
        client.name = changes["name"]
    if "description" in changes:
        client.description = changes["description"]
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _conflict("Client name already exists") from None
    await db.refresh(client)
    return await _out(db, client)


@router.post("/{client_id}/archive", response_model=ClientOut)
async def archive_client(
    client_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ClientOut:
    client = await _get_client(db, client_id)
    now = datetime.now(timezone.utc)
    if client.archived_at is None:
        client.archived_at = now
    await db.execute(
        update(Project)
        .where(Project.client_id == client.id, Project.archived_at.is_(None))
        .values(archived_at=now)
    )
    await db.commit()
    await db.refresh(client)
    return await _out(db, client)


@router.post("/{client_id}/restore", response_model=ClientOut)
async def restore_client(
    client_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ClientOut:
    client = await _get_client(db, client_id)
    if client.archived_at is not None and await _active_name_taken(
        db, client.name, client.id
    ):
        raise _conflict("Client name already exists")
    client.archived_at = None
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _conflict("Client name already exists") from None
    await db.refresh(client)
    return await _out(db, client)


@router.delete("/{client_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_client(
    client_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    client = await _get_client(db, client_id)
    counts = await _project_counts(db, [client.id])
    if counts.get(client.id, 0) > 0:
        raise _conflict("Client has projects")
    await db.delete(client)
    await db.commit()
    return Response(status_code=HTTPStatus.NO_CONTENT)
