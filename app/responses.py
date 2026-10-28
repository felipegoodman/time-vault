import json
from collections.abc import Callable
from http import HTTPStatus

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ApiResponse:
    def __init__(
        self,
        success: bool,
        data: object,
        message: str,
        code: str | None = None,
    ) -> None:
        self.success = success
        self.data = data
        self.message = message
        self.code = code

    def as_dict(self) -> dict[str, object]:
        body: dict[str, object] = {
            "success": self.success,
            "data": self.data,
            "message": self.message,
        }
        if self.code is not None:
            body["error"] = {"code": self.code}
        return body

    @classmethod
    def success(cls, data: object, status: HTTPStatus = HTTPStatus.OK) -> "ApiResponse":
        status = HTTPStatus(status)
        return cls(True, data, status.phrase)

    @classmethod
    def error(cls, status: HTTPStatus, message: str | None = None) -> "ApiResponse":
        status = HTTPStatus(status)
        return cls(False, None, message or status.phrase, status.name)


def _message(status: HTTPStatus, detail: object) -> str:
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list) and detail and isinstance(detail[0], dict):
        message = detail[0].get("msg")
        if isinstance(message, str) and message:
            return message
    return status.phrase


async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    status = HTTPStatus(exc.status_code)
    return JSONResponse(
        status_code=status,
        content=ApiResponse.error(status, _message(status, exc.detail)).as_dict(),
        headers=exc.headers,
    )


async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    status = HTTPStatus.UNPROCESSABLE_ENTITY
    return JSONResponse(
        status_code=status,
        content=ApiResponse.error(status, _message(status, exc.errors())).as_dict(),
    )


class ApiResponseMiddleware:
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

        status = HTTPStatus.OK
        headers: list[tuple[bytes, bytes]] = []
        chunks = bytearray()

        async def send_wrapper(message: dict) -> None:
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status = HTTPStatus(message["status"])
                headers = list(message.get("headers", []))
                return
            if message["type"] != "http.response.body":
                await send(message)
                return
            chunks.extend(message.get("body", b""))
            if message.get("more_body"):
                return

            body = _wrap_success(status, headers, bytes(chunks))
            if body is None:
                await send(
                    {"type": "http.response.start", "status": int(status), "headers": headers}
                )
                await send({"type": "http.response.body", "body": bytes(chunks)})
                return

            encoded = json.dumps(body).encode()
            kept = [
                (key, value)
                for key, value in headers
                if key.lower() not in {b"content-type", b"content-length"}
            ]
            kept.append((b"content-type", b"application/json"))
            kept.append((b"content-length", str(len(encoded)).encode()))
            await send(
                {"type": "http.response.start", "status": int(status), "headers": kept}
            )
            await send({"type": "http.response.body", "body": encoded})

        await self.app(scope, receive, send_wrapper)


def _wrap_success(
    status: HTTPStatus,
    headers: list[tuple[bytes, bytes]],
    raw: bytes,
) -> dict[str, object] | None:
    if status >= HTTPStatus.BAD_REQUEST or not raw:
        return None
    content_type = ""
    for key, value in headers:
        if key.lower() == b"content-type":
            content_type = value.decode()
            break
    if "application/json" not in content_type.lower():
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, dict) and "success" in payload and "data" in payload:
        return None
    return ApiResponse.success(payload, status).as_dict()
