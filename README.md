# Time Tracker API

FastAPI service for time entries, projects, clients, reports, and analytics.

## Configuration

Copy `.env.example` to `.env` and set at least:

- `DATABASE_URL`
- `JWT_SECRET`
- `APP_TIMEZONE` — IANA timezone for civil days (default `America/Bogota`)

`APP_TIMEZONE` must match `VITE_APP_TIMEZONE` in the web client.

Date handling rules: [docs/date-and-time.md](docs/date-and-time.md).

## Run

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## Tests

```bash
./venv/bin/python -m pytest
```
