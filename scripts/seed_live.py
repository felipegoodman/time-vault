#!/usr/bin/env python3
"""Create users, projects, and time entries through the API.

Each entry is a normal POST /api/v1/track/entries, so the running API emits
ENTRY_CREATED for connected dashboards. Time and Analytics refresh from those
events. Reports still updates when you press Run.

    python scripts/seed_live.py --users 3 --projects 3 --entries 12
    python scripts/seed_live.py --rollback

The API process must already be running. Rollback deletes the entries,
projects, and client from the last run through the API, then removes only
the users this script registered. There is no user-delete endpoint.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from sqlalchemy import delete  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.config import settings  # noqa: E402
from app.models import User  # noqa: E402

STATE_PATH = Path(__file__).with_name(".seed-live-state.json")
USER_PASSWORD = "live-seed-pass"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--users", type=int, default=3, help="users to register")
    parser.add_argument("--projects", type=int, default=3, help="projects to create")
    parser.add_argument("--entries", type=int, default=12, help="time entries to post")
    parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="seconds to wait between entries so events are visible",
    )
    parser.add_argument(
        "--api-url",
        default="http://127.0.0.1:8000",
        help="running API base URL",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="delete everything created by the last run",
    )
    return parser.parse_args()


class Api:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def request(
        self,
        method: str,
        path: str,
        token: str | None = None,
        body: object | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = _error_message(exc)
            if missing_ok and exc.code == 404:
                return None
            raise SystemExit(f"{method} {path} failed ({exc.code}): {detail}") from None
        except urllib.error.URLError as exc:
            raise SystemExit(f"Cannot reach {self.base_url}: {exc.reason}") from None
        if not raw:
            return None
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("success") is not True:
            message = payload.get("message") if isinstance(payload, dict) else raw
            raise SystemExit(f"{method} {path} failed: {message}")
        return payload.get("data")


def _error_message(exc: urllib.error.HTTPError) -> str:
    raw = exc.read()
    if not raw:
        return str(exc.reason)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return raw.decode(errors="replace")
    if isinstance(payload, dict) and payload.get("message"):
        return str(payload["message"])
    return raw.decode(errors="replace")


def _login(api: Api, email: str, password: str) -> str:
    data = api.request(
        "POST",
        "/api/v1/auth/login",
        body={"email": email, "password": password},
    )
    if not isinstance(data, dict) or not isinstance(data.get("access_token"), str):
        raise SystemExit(f"Login for {email} did not return a token")
    return data["access_token"]


def _admin_token(api: Api) -> str:
    email = settings.admin_email
    password = settings.admin_password
    if not email or not password:
        raise SystemExit("Set ADMIN_EMAIL and ADMIN_PASSWORD in the backend .env")
    return _login(api, email, password)


def _load_state() -> dict[str, object]:
    if not STATE_PATH.is_file():
        raise SystemExit(f"Nothing to roll back. Missing {STATE_PATH.name}")
    payload = json.loads(STATE_PATH.read_text())
    if not isinstance(payload, dict):
        raise SystemExit(f"{STATE_PATH.name} is not a seed record")
    return payload


def _save_state(state: dict[str, object]) -> None:
    STATE_PATH.write_text(json.dumps(state, indent=2) + "\n")


def _require_positive(name: str, value: int) -> None:
    if value < 1:
        raise SystemExit(f"{name} must be >= 1")


def seed(api: Api, users: int, projects: int, entries: int, interval: float) -> None:
    _require_positive("users", users)
    _require_positive("projects", projects)
    _require_positive("entries", entries)
    if interval < 0:
        raise SystemExit("interval must be >= 0")
    if STATE_PATH.is_file():
        raise SystemExit(
            "A previous seed is still recorded. Run with --rollback before seeding again."
        )

    admin = _admin_token(api)
    stamp = int(time.time())
    client = api.request(
        "POST",
        "/api/v1/clients",
        token=admin,
        body={"name": f"Live {stamp}", "description": "Created by scripts/seed_live.py"},
    )
    client_id = _id_of(client, "client")
    state: dict[str, object] = {
        "client_id": client_id,
        "project_ids": [],
        "user_ids": [],
        "entry_ids": [],
    }
    _save_state(state)
    print(f"client Live {stamp} (id {client_id})")

    project_rows: list[dict[str, object]] = []
    for index in range(1, projects + 1):
        name = f"Live {stamp} #{index}"
        created = api.request(
            "POST",
            "/api/v1/projects",
            token=admin,
            body={
                "name": name,
                "description": "Created by scripts/seed_live.py",
                "client_id": client_id,
            },
        )
        project_id = _id_of(created, "project")
        project_rows.append({"id": project_id, "name": name})
        state["project_ids"] = [project["id"] for project in project_rows]
        _save_state(state)
        print(f"project {name}")

    user_rows: list[dict[str, object]] = []
    for index in range(1, users + 1):
        email = f"live-{stamp}-{index}@example.com"
        registered = api.request(
            "POST",
            "/api/v1/auth/register",
            body={
                "email": email,
                "first_name": f"Live{index}",
                "last_name": "Seed",
                "password": USER_PASSWORD,
            },
        )
        user_id = _id_of(registered, "user")
        for project in project_rows:
            api.request(
                "POST",
                f"/api/v1/projects/{project['id']}/members",
                token=admin,
                body={"user_id": user_id},
            )
        user_rows.append(
            {
                "id": user_id,
                "email": email,
                "token": _login(api, email, USER_PASSWORD),
                "first_name": f"Live{index}",
            }
        )
        state["user_ids"] = [user["id"] for user in user_rows]
        _save_state(state)
        print(f"user {email}")

    print(
        f"posting {entries} entries, {interval:.1f}s apart "
        "(Time and Analytics update live; Reports updates on Run)"
    )
    entry_ids: list[int] = []
    now = datetime.now(timezone.utc)
    for index in range(entries):
        user = user_rows[index % len(user_rows)]
        project = project_rows[index % len(project_rows)]
        duration = random.randint(5 * 60, 40 * 60)
        end = now - timedelta(seconds=index * 90)
        start = end - timedelta(seconds=duration)
        created = api.request(
            "POST",
            "/api/v1/track/entries",
            token=str(user["token"]),
            body={
                "project_id": project["id"],
                "start_time": start.isoformat(),
                "duration_seconds": duration,
                "description": f"{user['first_name']} on {project['name']}",
            },
        )
        entry_id = _id_of(created, "entry")
        entry_ids.append(entry_id)
        state["entry_ids"] = entry_ids
        _save_state(state)
        print(f"entry {index + 1}/{entries} id {entry_id} {project['name']}")
        if interval > 0 and index + 1 < entries:
            time.sleep(interval)

    print(f"done. state saved to {STATE_PATH}")


def rollback(api: Api) -> None:
    state = _load_state()
    admin = _admin_token(api)
    entry_ids = _int_list(state.get("entry_ids"))
    project_ids = _int_list(state.get("project_ids"))
    user_ids = _int_list(state.get("user_ids"))
    client_id = state.get("client_id")
    if not isinstance(client_id, int):
        raise SystemExit("Seed record has no client id")

    for entry_id in entry_ids:
        api.request(
            "DELETE",
            f"/api/v1/track/entries/{entry_id}",
            token=admin,
            missing_ok=True,
        )
    print(f"deleted {len(entry_ids)} entries")

    for project_id in project_ids:
        for user_id in user_ids:
            api.request(
                "DELETE",
                f"/api/v1/projects/{project_id}/members/{user_id}",
                token=admin,
                missing_ok=True,
            )
        api.request(
            "DELETE",
            f"/api/v1/projects/{project_id}",
            token=admin,
            missing_ok=True,
        )
    print(f"deleted {len(project_ids)} projects")

    api.request(
        "DELETE",
        f"/api/v1/clients/{client_id}",
        token=admin,
        missing_ok=True,
    )
    print(f"deleted client {client_id}")

    removed = asyncio.run(_delete_seed_users(user_ids))
    print(f"deleted {removed} users")
    STATE_PATH.unlink()
    print("rollback complete")


async def _delete_seed_users(user_ids: list[int]) -> int:
    if not user_ids:
        return 0
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            result = await session.execute(
                delete(User).where(
                    User.id.in_(user_ids),
                    User.is_admin.is_(False),
                    User.email.like("live-%@example.com"),
                )
            )
            await session.commit()
            return int(result.rowcount or 0)
    finally:
        await engine.dispose()


def _id_of(payload: object, label: str) -> int:
    if isinstance(payload, dict) and isinstance(payload.get("id"), int):
        return payload["id"]
    raise SystemExit(f"{label} response did not include an id")


def _int_list(value: object) -> list[int]:
    if not isinstance(value, list) or not all(isinstance(item, int) for item in value):
        raise SystemExit("Seed record is missing ids")
    return value


def main() -> None:
    args = parse_args()
    api = Api(args.api_url)
    if args.rollback:
        rollback(api)
        return
    seed(api, args.users, args.projects, args.entries, args.interval)


if __name__ == "__main__":
    main()
