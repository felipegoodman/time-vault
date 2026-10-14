#!/usr/bin/env python3
"""Stress test: bulk insert and query latency against TimescaleDB."""

from __future__ import annotations

import argparse
import asyncio
import random
import statistics
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.models import TimeEntry  # noqa: E402

# asyncpg/PostgreSQL limit ~32767 bind params; 7 cols * 4500 rows stays under.
INSERT_SUB_BATCH = 4500

USER_POOL_SIZE = 1000
PROJECT_POOL_SIZE = 200


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Time Tracker benchmark")
    parser.add_argument("--rows", type=int, default=5_000_000)
    parser.add_argument("--chunk-size", type=int, default=50_000)
    parser.add_argument("--truncate", action="store_true", help="TRUNCATE time_entries")
    parser.add_argument(
        "--compress",
        action="store_true",
        help="Manually compress chunks older than 30 days before query benchmarks",
    )
    parser.add_argument("--query-runs", type=int, default=5)
    return parser.parse_args()


def generate_rows(count: int) -> list[dict]:
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(days=365)
    window_seconds = int((now - window_start).total_seconds())

    users = [f"user_{i:04d}" for i in range(USER_POOL_SIZE)]
    projects = [f"project_{i:03d}" for i in range(PROJECT_POOL_SIZE)]

    rows: list[dict] = []
    for _ in range(count):
        start_time = window_start + timedelta(
            seconds=random.randint(0, max(window_seconds, 1))
        )
        duration = random.randint(60, 8 * 3600)
        end_time = start_time + timedelta(seconds=duration)
        rows.append(
            {
                "start_time": start_time,
                "id": uuid.uuid4(),
                "user_id": random.choice(users),
                "project_id": random.choice(projects),
                "end_time": end_time,
                "duration_seconds": duration,
                "description": None,
            }
        )
    return rows


async def truncate_table(session: AsyncSession) -> None:
    await session.execute(text("TRUNCATE time_entries"))
    await session.commit()


async def bulk_insert(
    session: AsyncSession,
    rows: list[dict],
    chunk_size: int,
) -> float:
    t0 = time.perf_counter()
    for chunk_start in range(0, len(rows), chunk_size):
        chunk = rows[chunk_start : chunk_start + chunk_size]
        for sub_start in range(0, len(chunk), INSERT_SUB_BATCH):
            sub = chunk[sub_start : sub_start + INSERT_SUB_BATCH]
            await session.execute(insert(TimeEntry).values(sub))
        await session.commit()
    return time.perf_counter() - t0


async def compress_old_chunks(session: AsyncSession) -> None:
    result = await session.execute(
        text(
            """
            SELECT compress_chunk(i, if_not_compressed => true)
            FROM show_chunks('time_entries', older_than => INTERVAL '30 days') i
            """
        )
    )
    await session.commit()
    compressed = len(result.fetchall())
    print(f"Compressed {compressed} chunk(s).")


async def history_query(session: AsyncSession, user_id: str) -> None:
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=7)
    stmt = (
        select(TimeEntry)
        .where(TimeEntry.user_id == user_id)
        .where(TimeEntry.start_time >= start)
        .order_by(TimeEntry.start_time.desc())
        .limit(50)
    )
    await session.execute(stmt)


async def analytics_query(session: AsyncSession, user_id: str) -> None:
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=180)
    day_bucket = func.time_bucket(
        text("INTERVAL '1 day'"),
        TimeEntry.start_time,
    ).label("day")
    stmt = (
        select(
            day_bucket,
            func.coalesce(func.sum(TimeEntry.duration_seconds), 0),
        )
        .where(TimeEntry.user_id == user_id)
        .where(TimeEntry.start_time >= start)
        .where(TimeEntry.start_time <= now)
        .group_by(day_bucket)
        .order_by(day_bucket)
    )
    await session.execute(stmt)


async def measure_latency_ms(
    session: AsyncSession,
    coro_factory,
    runs: int,
) -> float:
    await coro_factory(session)
    timings: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        await coro_factory(session)
        timings.append((time.perf_counter() - t0) * 1000)
    return statistics.median(timings)


async def main() -> None:
    args = parse_args()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    async_session = async_sessionmaker(engine, expire_on_commit=False)

    sample_user = "user_0000"

    print(f"Generating {args.rows:,} rows in memory...")
    gen_t0 = time.perf_counter()
    rows = generate_rows(args.rows)
    gen_elapsed = time.perf_counter() - gen_t0
    print(f"Generation time: {gen_elapsed:.2f}s")

    async with async_session() as session:
        if args.truncate:
            print("Truncating time_entries...")
            await truncate_table(session)

        print(
            f"Bulk insert: {args.rows:,} rows in chunks of {args.chunk_size:,} "
            f"(sub-batches of {INSERT_SUB_BATCH:,})..."
        )
        insert_elapsed = await bulk_insert(session, rows, args.chunk_size)
        rps = args.rows / insert_elapsed if insert_elapsed > 0 else 0
        print(f"Total insert time: {insert_elapsed:.2f}s ({rps:,.0f} rows/s)")

        if args.compress:
            await compress_old_chunks(session)

        history_ms = await measure_latency_ms(
            session,
            lambda s: history_query(s, sample_user),
            args.query_runs,
        )
        analytics_ms = await measure_latency_ms(
            session,
            lambda s: analytics_query(s, sample_user),
            args.query_runs,
        )

    await engine.dispose()

    print(f"History query latency (7 days, user={sample_user}): {history_ms:.2f} ms")
    print(
        f"Daily analytics latency (6 months, user={sample_user}): "
        f"{analytics_ms:.2f} ms"
    )


if __name__ == "__main__":
    asyncio.run(main())
