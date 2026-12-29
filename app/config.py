from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://timetracker:timetracker@localhost:5432/timetracker"
    )
    jwt_secret: str = "change-me"
    access_token_expire_minutes: int = 60 * 24
    admin_email: str | None = None
    admin_password: str | None = None
    app_timezone: str = "America/Bogota"


settings = Settings()
