from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class StartRequest(BaseModel):
    user_id: str = Field(..., max_length=50)
    project_id: str | None = Field(None, max_length=50)


class StartResponse(BaseModel):
    id: UUID
    start_time: datetime


class TimeEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    start_time: datetime
    user_id: str
    project_id: str | None
    end_time: datetime | None
    duration_seconds: int | None
    description: str | None


class HistoryResponse(BaseModel):
    items: list[TimeEntryOut]
    limit: int
    offset: int


class DailyAnalyticsItem(BaseModel):
    day: datetime
    total_seconds: int
