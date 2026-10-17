from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://timetracker:timetracker@localhost:5432/timetracker"
    )
    bench_timescale_url: str = (
        "postgresql+asyncpg://timetracker:timetracker@localhost:5434/timetracker"
    )
    bench_postgres_url: str = (
        "postgresql+asyncpg://timetracker:timetracker@localhost:5433/timetracker"
    )


settings = Settings()
