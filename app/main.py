from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.database import engine
from app.routers.auth import ensure_admin_user, router as auth_router, users_router
from app.routers.projects import router as projects_router
from app.routers.track import router as track_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await ensure_admin_user()
    yield
    await engine.dispose()


app = FastAPI(title="Time Tracker", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(projects_router)
app.include_router(track_router)
