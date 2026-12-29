from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=8, max_length=72)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    first_name: str
    last_name: str
    is_admin: bool


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8, max_length=72)


class ClientCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None


class ClientUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None


class ClientOut(BaseModel):
    id: int
    name: str
    description: str | None
    archived_at: datetime | None
    project_count: int


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None
    client_id: int


class ProjectUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None
    client_id: int | None = None


class ProjectOut(BaseModel):
    id: int
    name: str
    description: str | None
    client_id: int
    client_name: str
    archived_at: datetime | None
    has_time_entries: bool


class MemberAdd(BaseModel):
    user_id: int


class StartRequest(BaseModel):
    project_id: int


class StartResponse(BaseModel):
    id: int
    start_time: datetime


class TimeEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    start_time: datetime
    user_id: int
    project_id: int
    end_time: datetime | None
    duration_seconds: int | None
    description: str | None


class HistoryResponse(BaseModel):
    items: list[TimeEntryOut]
    page: int
    page_size: int


class DailyAnalyticsItem(BaseModel):
    day: datetime
    total_seconds: int


class StopRequest(BaseModel):
    description: str | None = None


class EntryCreate(BaseModel):
    project_id: int
    start_time: datetime
    description: str | None = None
    duration_seconds: int | None = None
    end_time: datetime | None = None


class EntryPatch(BaseModel):
    description: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    duration_seconds: int | None = None


class AnalyticsItem(BaseModel):
    day: date
    project_id: int
    user_id: int
    total_seconds: int


class ReportEntryOut(BaseModel):
    id: int
    description: str | None
    project_name: str
    client_name: str
    start_time: datetime
    end_time: datetime
    duration_seconds: int
