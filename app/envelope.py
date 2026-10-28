import json
from collections.abc import Callable

_DETAIL_CODES = {
    "Invalid email or password": "INVALID_CREDENTIALS",
    "Invalid or expired token": "UNAUTHORIZED",
    "Not authenticated": "UNAUTHORIZED",
    "Admin access required": "FORBIDDEN",
    "Email already registered": "EMAIL_ALREADY_REGISTERED",
    "Project not found": "NOT_FOUND",
    "Project name already exists": "PROJECT_NAME_EXISTS",
    "User not found": "USER_NOT_FOUND",
    "User is already a member": "ALREADY_A_MEMBER",
    "Member not found": "MEMBER_NOT_FOUND",
    "Not a member of this project": "NOT_A_MEMBER",
    "Cannot view another user's time entries": "FORBIDDEN",
    "Cannot edit this time entry": "FORBIDDEN",
    "Time entry not found": "TIME_ENTRY_NOT_FOUND",
    "Time entry already stopped": "ENTRY_ALREADY_STOPPED",
    "Time entry already open": "ENTRY_ALREADY_OPEN",
    "Open entry only accepts a description change": "OPEN_ENTRY_LOCKED",
}

_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    500: "INTERNAL_ERROR",
}


def _success_message(method: str, path: str, data: object) -> str:
    if path == "/api/v1/auth/login":
        return "Logged in"
    if path == "/api/v1/auth/register":
        return "User registered"
    if path == "/api/v1/users/me":
        return "User loaded"
    if path == "/api/v1/users":
        return "Users loaded"
    if path == "/api/v1/projects" and method == "GET":
        return "Projects loaded"
    if path == "/api/v1/projects" and method == "POST":
        return "Project created"
    if path.startswith("/api/v1/projects/") and path.endswith("/members") and method == "GET":
        return "Members loaded"
    if path.startswith("/api/v1/projects/") and path.endswith("/members") and method == "POST":
        return "Member added"
    if "/members/" in path and method == "DELETE":
        return "Member removed"
    if path.startswith("/api/v1/projects/") and method == "PATCH":
        return "Project updated"
    if path == "/api/v1/track/start":
        return "Timer started"
    if path == "/api/v1/track/active":
        return "Active entry loaded" if data is not None else "No active entry"
    if path == "/api/v1/track/entries" and method == "POST":
        return "Entry created"
    if path.startswith("/api/v1/track/entries/") and method == "PATCH":
        return "Entry updated"
    if path.startswith("/api/v1/track/entries/") and method == "DELETE":
        return "Entry deleted"
    if path.endswith("/stop"):
        return "Timer stopped"
    if path == "/api/v1/track/history":
        return "History loaded"
    if path == "/api/v1/track/analytics/daily":
        return "Daily analytics loaded"
    if path == "/api/v1/track/analytics":
        return "Analytics loaded"
    return "OK"


def _error_message(payload: object) -> str:
    if isinstance(payload, dict) and "detail" in payload:
        detail = payload["detail"]
        if isinstance(detail, str):
            return detail
        if isinstance(detail, list) and detail:
            first = detail[0]
            if isinstance(first, dict) and "msg" in first:
                return str(first["msg"])
    return "Request failed"


def _error_code(status: int, payload: object, message: str) -> str:
    if status == 422:
        return "VALIDATION_ERROR"
    if message in _DETAIL_CODES:
        return _DETAIL_CODES[message]
    return _STATUS_CODES.get(status, "HTTP_ERROR")


def _is_json(content_type: str) -> bool:
    return "application/json" in content_type.lower()


def _already_enveloped(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and "success" in payload
        and "data" in payload
        and "message" in payload
    )


def build_envelope(
    status: int,
    method: str,
    path: str,
    raw: bytes,
    content_type: str,
) -> tuple[int, bytes] | None:
    if status == 204 or not raw:
        if status >= 400:
            body = {
                "success": False,
                "data": None,
                "message": "Request failed",
                "error": {"code": _STATUS_CODES.get(status, "HTTP_ERROR")},
            }
            return status, json.dumps(body).encode()
        if status == 204 or status < 400:
            message = _success_message(method, path, None)
            body = {"success": True, "data": None, "message": message}
            return 200 if status == 204 else status, json.dumps(body).encode()

    if not _is_json(content_type):
        return None

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None

    if _already_enveloped(payload):
        return None

    if status >= 400:
        message = _error_message(payload)
        body = {
            "success": False,
            "data": None,
            "message": message,
            "error": {"code": _error_code(status, payload, message)},
        }
        return status, json.dumps(body).encode()

    body = {
        "success": True,
        "data": payload,
        "message": _success_message(method, path, payload),
    }
    return status, json.dumps(body).encode()


class EnvelopeMiddleware:
    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path.startswith(("/docs", "/redoc", "/openapi.json")):
            await self.app(scope, receive, send)
            return

        status = 200
        headers: list[tuple[bytes, bytes]] = []
        chunks = bytearray()

        async def send_wrapper(message: dict) -> None:
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = list(message.get("headers", []))
                return
            if message["type"] != "http.response.body":
                await send(message)
                return
            chunks.extend(message.get("body", b""))
            if message.get("more_body"):
                return

            content_type = ""
            for key, value in headers:
                if key.lower() == b"content-type":
                    content_type = value.decode()
                    break
            wrapped = build_envelope(
                status,
                scope.get("method", "GET"),
                path,
                bytes(chunks),
                content_type,
            )
            if wrapped is None:
                await send(
                    {"type": "http.response.start", "status": status, "headers": headers}
                )
                await send({"type": "http.response.body", "body": bytes(chunks)})
                return

            new_status, body = wrapped
            kept = [
                (key, value)
                for key, value in headers
                if key.lower() not in {b"content-type", b"content-length"}
            ]
            kept.append((b"content-type", b"application/json"))
            kept.append((b"content-length", str(len(body)).encode()))
            await send(
                {"type": "http.response.start", "status": new_status, "headers": kept}
            )
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, send_wrapper)
