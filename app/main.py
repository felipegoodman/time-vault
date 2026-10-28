from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.database import engine
from app.envelope import EnvelopeMiddleware
from app.routers.auth import ensure_admin_user, router as auth_router, users_router
from app.routers.projects import router as projects_router
from app.routers.track import router as track_router
from app.routers.ws import router as ws_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await ensure_admin_user()
    yield
    await engine.dispose()


app = FastAPI(title="Time Tracker", lifespan=lifespan)
app.add_middleware(EnvelopeMiddleware)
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
app.include_router(projects_router)
app.include_router(track_router)
app.include_router(ws_router)
