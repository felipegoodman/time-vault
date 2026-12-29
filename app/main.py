from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.app_timezone import get_app_timezone_name
from app.database import engine
from app.responses import ApiResponseMiddleware, http_error, validation_error
from app.routers.auth import ensure_admin_user, router as auth_router, users_router
from app.routers.clients import router as clients_router
from app.routers.projects import router as projects_router
from app.routers.reports import router as reports_router
from app.routers.track import router as track_router
from app.routers.ws import router as ws_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    print(f"APP_TIMEZONE={get_app_timezone_name()}")
    await ensure_admin_user()
    yield
    await engine.dispose()


app = FastAPI(title="Time Tracker", lifespan=lifespan)
app.add_exception_handler(HTTPException, http_error)
app.add_exception_handler(RequestValidationError, validation_error)
app.add_middleware(ApiResponseMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=False,
)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(clients_router)
app.include_router(projects_router)
app.include_router(reports_router)
app.include_router(track_router)
app.include_router(ws_router)
