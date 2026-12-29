import json
from dataclasses import dataclass

from fastapi import WebSocket

from app.schemas import TimeEntryOut


@dataclass
class _Connection:
    websocket: WebSocket
    user_id: int
    is_admin: bool


class Hub:
    def __init__(self) -> None:
        self._connections: list[_Connection] = []

    async def connect(self, websocket: WebSocket, user_id: int, is_admin: bool) -> None:
        await websocket.accept()
        self._connections.append(
            _Connection(websocket=websocket, user_id=user_id, is_admin=is_admin)
        )

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections = [
            conn for conn in self._connections if conn.websocket is not websocket
        ]

    async def publish(self, event: str, entry: object, owner_id: int) -> None:
        payload = json.dumps(
            {
                "event": event,
                "entry": TimeEntryOut.model_validate(entry).model_dump(mode="json"),
            }
        )
        dead: list[WebSocket] = []
        for conn in list(self._connections):
            if conn.user_id != owner_id and not conn.is_admin:
                continue
            try:
                await conn.websocket.send_text(payload)
            except Exception:
                dead.append(conn.websocket)
        for websocket in dead:
            self.disconnect(websocket)


hub = Hub()
