import jwt
from fastapi import APIRouter, WebSocket
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.config import settings
from app.database import async_session_factory
from app.models import User
from app.realtime import hub

router = APIRouter(prefix="/api/v1", tags=["realtime"])


async def _user_from_token(token: str) -> tuple[int, bool] | None:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        return None
    async with async_session_factory() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
    if user is None:
        return None
    return user.id, user.is_admin


@router.websocket("/ws")
async def track_events(websocket: WebSocket, token: str | None = None) -> None:
    identity = await _user_from_token(token) if token else None
    if identity is None:
        await websocket.close(code=1008)
        return
    user_id, is_admin = identity
    await hub.connect(websocket, user_id, is_admin)
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(websocket)
