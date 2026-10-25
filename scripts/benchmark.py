#!/usr/bin/env python3
"""Stress test and Timescale vs Postgres comparison benchmark."""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import random
import statistics
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.models import TimeEntry  # noqa: E402

_SCRIPTS = ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
from benchmark_migrations import REVISION_BASE, REVISION_HEAD  # noqa: E402

INSERT_SUB_BATCH = 4500
USER_POOL_SIZE = 1000
PROJECT_POOL_SIZE = 200
SAMPLE_USER = "user_0000"
# Ephemeral index for --id-index runs (created before queries, dropped after).
BENCH_ID_INDEX_NAME = "idx_bench_time_entries_id"

DEFAULT_BENCH_TIMESCALE_URL = (
    "postgresql+asyncpg://timetracker:timetracker@localhost:5434/timetracker"
)
DEFAULT_BENCH_POSTGRES_URL = (
    "postgresql+asyncpg://timetracker:timetracker@localhost:5433/timetracker"
)


@dataclass(frozen=True)
class BenchmarkQuery:
    query_id: str
    description: str
    sql_common: str | None = None
    sql_timescale: str | None = None
    sql_postgres: str | None = None

    def sql_for(self, engine: str) -> str:
        if self.sql_common is not None:
            return self.sql_common
        if engine == "timescale":
            if self.sql_timescale is None:
                raise ValueError(f"No timescale SQL for {self.query_id}")
            return self.sql_timescale
        if self.sql_postgres is None:
            raise ValueError(f"No postgres SQL for {self.query_id}")
        return self.sql_postgres


# Month fully outside the 30-day compression window, still inside the 365-day dataset.
_OLD_MONTH_START = "date_trunc('month', NOW() - INTERVAL '60 days')"
_OLD_MONTH_END = f"{_OLD_MONTH_START} + INTERVAL '1 month'"


BENCHMARK_QUERIES: list[BenchmarkQuery] = [
    BenchmarkQuery(
        query_id="history_7d_limit50",
        description="Historial 7 dias, limit 50",
        sql_common="""
            SELECT id, start_time, user_id, project_id, end_time, duration_seconds
            FROM time_entries
            WHERE user_id = :user_id
              AND start_time >= NOW() - INTERVAL '7 days'
            ORDER BY start_time DESC
            LIMIT 50
        """,
    ),
    BenchmarkQuery(
        query_id="count_user_7d",
        description="Conteo usuario ultimos 7 dias",
        sql_common="""
            SELECT COUNT(*)
            FROM time_entries
            WHERE user_id = :user_id
              AND start_time >= NOW() - INTERVAL '7 days'
        """,
    ),
    BenchmarkQuery(
        query_id="count_user_all",
        description="Conteo usuario sin filtro temporal",
        sql_common="""
            SELECT COUNT(*)
            FROM time_entries
            WHERE user_id = :user_id
        """,
    ),
    BenchmarkQuery(
        query_id="analytics_daily_6mo",
        description="Agregacion diaria 6 meses",
        sql_timescale="""
            SELECT time_bucket('1 day', start_time) AS day,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds
            FROM time_entries
            WHERE user_id = :user_id
              AND start_time >= NOW() - INTERVAL '180 days'
              AND start_time <= NOW()
            GROUP BY day
            ORDER BY day
        """,
        sql_postgres="""
            SELECT date_trunc('day', start_time AT TIME ZONE 'UTC') AS day,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds
            FROM time_entries
            WHERE user_id = :user_id
              AND start_time >= NOW() - INTERVAL '180 days'
              AND start_time <= NOW()
            GROUP BY day
            ORDER BY day
        """,
    ),
    BenchmarkQuery(
        query_id="sum_duration_6mo",
        description="Suma duration_seconds 6 meses",
        sql_common="""
            SELECT COALESCE(SUM(duration_seconds), 0)
            FROM time_entries
            WHERE user_id = :user_id
              AND start_time >= NOW() - INTERVAL '180 days'
              AND start_time <= NOW()
        """,
    ),
    BenchmarkQuery(
        query_id="lookup_by_id",
        description="Lookup by id only (naive stop; scans all hypertable chunks)",
        sql_common="""
            SELECT *
            FROM time_entries
            WHERE id = (SELECT id FROM time_entries LIMIT 1)
        """,
    ),
    BenchmarkQuery(
        query_id="lookup_by_start_time_and_id",
        description="Lookup by PK (start_time, id) — recommended stop after /start",
        sql_common="""
            SELECT *
            FROM time_entries
            WHERE (start_time, id) = (
                SELECT start_time, id FROM time_entries LIMIT 1
            )
        """,
    ),
]


TIMESCALE_ADVANTAGE_QUERIES: list[BenchmarkQuery] = [
    BenchmarkQuery(
        query_id="project_month_all",
        description="Horas por proyecto en un mes viejo",
        sql_common=f"""
            SELECT project_id,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds,
                   COUNT(*) AS entries
            FROM time_entries
            WHERE start_time >= {_OLD_MONTH_START}
              AND start_time < {_OLD_MONTH_END}
            GROUP BY project_id
            ORDER BY total_seconds DESC
        """,
    ),
    BenchmarkQuery(
        query_id="global_daily_6mo",
        description="Serie diaria global 6 meses",
        sql_timescale="""
            SELECT time_bucket('1 day', start_time) AS day,
                   COUNT(*) AS entries,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds
            FROM time_entries
            WHERE start_time >= NOW() - INTERVAL '180 days'
              AND start_time < NOW()
            GROUP BY day
            ORDER BY day
        """,
        sql_postgres="""
            SELECT date_trunc('day', start_time AT TIME ZONE 'UTC') AS day,
                   COUNT(*) AS entries,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds
            FROM time_entries
            WHERE start_time >= NOW() - INTERVAL '180 days'
              AND start_time < NOW()
            GROUP BY day
            ORDER BY day
        """,
    ),
    BenchmarkQuery(
        query_id="top_projects_30d",
        description="Top proyectos ultimos 30 dias",
        sql_common="""
            SELECT project_id,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds
            FROM time_entries
            WHERE start_time >= NOW() - INTERVAL '30 days'
              AND start_time < NOW()
            GROUP BY project_id
            ORDER BY total_seconds DESC
            LIMIT 20
        """,
    ),
    BenchmarkQuery(
        query_id="cagg_project_daily_6mo",
        description="Continuous aggregate diario por proyecto, 6 meses",
        sql_timescale="""
            SELECT day, project_id, total_seconds
            FROM daily_project_totals
            WHERE day >= NOW() - INTERVAL '180 days'
              AND day < NOW()
            ORDER BY day
        """,
        sql_postgres="""
            SELECT date_trunc('day', start_time AT TIME ZONE 'UTC') AS day,
                   project_id,
                   COALESCE(SUM(duration_seconds), 0) AS total_seconds
            FROM time_entries
            WHERE start_time >= NOW() - INTERVAL '180 days'
              AND start_time < NOW()
            GROUP BY 1, 2
            ORDER BY 1, 2
        """,
    ),
]


@dataclass
class CsvRow:
    run_id: str
    timestamp: str
    engine: str
    rows: int
    metric: str
    value: str
    unit: str
    median_ms: str
    description: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Time Tracker benchmark")
    parser.add_argument(
        "--db",
        choices=("timescale", "postgres", "both"),
        default="timescale",
        help="Benchmark database target (bench compose services on 5434/5433)",
    )
    parser.add_argument("--rows", type=int, default=5_000_000)
    parser.add_argument("--chunk-size", type=int, default=50_000)
    parser.add_argument("--truncate", action="store_true", help="TRUNCATE time_entries")
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Run Alembic migrations for the selected engine before benchmark",
    )
    parser.add_argument(
        "--compress",
        action="store_true",
        help="Compress chunks older than 30 days (timescale only)",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="Run queries only. Do not generate, truncate, or insert rows.",
    )
    parser.add_argument("--query-runs", type=int, default=5)
    parser.add_argument("--seed", type=int, default=None, help="Random seed for data")
    parser.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL (ignores --db URL mapping)",
    )
    parser.add_argument(
        "--csv-out",
        default=None,
        help="CSV output path (default: results/benchmark_compare_<ts>.csv for --db both)",
    )
    parser.add_argument(
        "--id-index",
        action="store_true",
        help=(
            "Create idx on time_entries(id) before query timings and drop it after "
            "(benchmark-only; not applied via Alembic)"
        ),
    )
    return parser.parse_args()


def bench_url(engine: str) -> str:
    if engine == "timescale":
        return settings.bench_timescale_url
    return settings.bench_postgres_url


def run_migrations(database_url: str, engine: str) -> None:
    revision = REVISION_HEAD if engine == "timescale" else REVISION_BASE
    print(f"Running alembic upgrade {revision} ({engine})...")
    env = {**os.environ, "DATABASE_URL": database_url}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            "migrations/alembic.ini",
            "upgrade",
            revision,
        ],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(f"Alembic upgrade failed for {engine}")
    print(result.stdout)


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
                "user_id": random.choice(users),
                "project_id": random.choice(projects),
                "end_time": end_time,
                "duration_seconds": duration,
                "description": None,
            }
        )
    return rows


async def truncate_table(session: AsyncSession) -> None:
    await session.execute(text("TRUNCATE time_entries RESTART IDENTITY"))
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


async def ensure_daily_project_cagg(async_engine, *, refresh: bool) -> None:
    """Create the continuous aggregate Timescale reads in cagg_project_daily_6mo.

    Timescale requires this DDL and the refresh procedure outside a transaction.
    """
    autocommit_engine = async_engine.execution_options(isolation_level="AUTOCOMMIT")
    async with autocommit_engine.connect() as conn:
        exists = await conn.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM timescaledb_information.continuous_aggregates
                    WHERE view_name = 'daily_project_totals'
                )
                """
            )
        )
        already = bool(exists.scalar_one())
        if not already:
            print("Creating continuous aggregate daily_project_totals...")
            await conn.execute(
                text(
                    """
                    CREATE MATERIALIZED VIEW daily_project_totals
                    WITH (timescaledb.continuous) AS
                    SELECT time_bucket('1 day', start_time) AS day,
                           project_id,
                           SUM(duration_seconds) AS total_seconds,
                           COUNT(*) AS entries
                    FROM time_entries
                    GROUP BY day, project_id
                    WITH NO DATA
                    """
                )
            )
        await conn.execute(
            text(
                """
                ALTER MATERIALIZED VIEW daily_project_totals
                SET (timescaledb.materialized_only = true)
                """
            )
        )
        if refresh or not already:
            print("Refreshing continuous aggregate daily_project_totals...")
            t0 = time.perf_counter()
            await conn.execute(
                text(
                    "CALL refresh_continuous_aggregate('daily_project_totals', NULL, NULL)"
                )
            )
            print(f"Refresh time: {time.perf_counter() - t0:.2f}s")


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


async def run_sql(session: AsyncSession, sql: str, params: dict) -> None:
    await session.execute(text(sql), params)


async def measure_sql_median_ms(
    session: AsyncSession,
    sql: str,
    params: dict,
    runs: int,
) -> float:
    await run_sql(session, sql, params)
    timings: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        await run_sql(session, sql, params)
        timings.append((time.perf_counter() - t0) * 1000)
    return statistics.median(timings)


async def count_rows(session: AsyncSession) -> int:
    result = await session.execute(text("SELECT COUNT(*) FROM time_entries"))
    return int(result.scalar_one())


async def ensure_bench_id_index(session: AsyncSession) -> None:
    t0 = time.perf_counter()
    await session.execute(
        text(
            f"CREATE INDEX IF NOT EXISTS {BENCH_ID_INDEX_NAME} "
            "ON time_entries (id)"
        )
    )
    await session.commit()
    print(f"Benchmark id index ready ({time.perf_counter() - t0:.2f}s).")


async def drop_bench_id_index(session: AsyncSession) -> None:
    await session.execute(text(f"DROP INDEX IF EXISTS {BENCH_ID_INDEX_NAME}"))
    await session.commit()
    print("Dropped benchmark id index.")


LOOKUP_PARADIGM_NOTE = (
    "\n  Lookup paradigm (Timescale + compressed chunks):\n"
    "    id-only          → ChunkAppend over every chunk (ColumnarScan + bloom).\n"
    "    start_time + id  → PK + partition key; one chunk, index scan (use after /start).\n"
)


async def run_query_group(
    session: AsyncSession,
    queries: list[BenchmarkQuery],
    engine_name: str,
    params: dict,
    args: argparse.Namespace,
    run_id: str,
    ts: str,
    reported_rows: int,
    query_medians: dict[str, float],
    csv_rows: list[CsvRow],
) -> None:
    for bq in queries:
        if bq.query_id == "lookup_by_id":
            print(LOOKUP_PARADIGM_NOTE, end="")
        sql = bq.sql_for(engine_name)
        median_ms = await measure_sql_median_ms(
            session, sql, params, args.query_runs
        )
        query_medians[bq.query_id] = median_ms
        print(f"  {bq.query_id}: {median_ms:.2f} ms")
        csv_rows.append(
            CsvRow(
                run_id, ts, engine_name, reported_rows,
                bq.query_id, "", "ms", f"{median_ms:.4f}", bq.description
            )
        )


@dataclass
class EngineRunResult:
    engine: str
    rows: list[CsvRow]
    query_medians: dict[str, float]


async def run_engine_benchmark(
    engine_name: str,
    database_url: str,
    args: argparse.Namespace,
    run_id: str,
    ts: str,
    shared_rows: list[dict] | None,
) -> EngineRunResult:
    if args.migrate:
        run_migrations(database_url, engine_name)

    if args.compress and engine_name != "timescale":
        print("Warning: --compress ignored for postgres engine.")

    async_engine = create_async_engine(database_url, pool_pre_ping=True)
    async_session = async_sessionmaker(async_engine, expire_on_commit=False)

    csv_rows: list[CsvRow] = []
    query_medians: dict[str, float] = {}

    print(f"\n=== Engine: {engine_name} ({database_url}) ===")

    if args.skip_ingest:
        print("Skipping data generation and insert.")
    elif shared_rows is None:
        print(f"Generating {args.rows:,} rows in memory...")
        gen_t0 = time.perf_counter()
        rows = generate_rows(args.rows)
        gen_elapsed = time.perf_counter() - gen_t0
        print(f"Generation time: {gen_elapsed:.2f}s")
        csv_rows.append(
            CsvRow(
                run_id, ts, engine_name, args.rows,
                "data_generation_seconds", f"{gen_elapsed:.4f}", "seconds", "", ""
            )
        )
    else:
        rows = shared_rows
        print(f"Reusing {len(rows):,} pre-generated rows.")

    async with async_session() as session:
        if not args.skip_ingest:
            if args.truncate:
                print("Truncating time_entries...")
                await truncate_table(session)

            print(
                f"Bulk insert: {len(rows):,} rows in chunks of {args.chunk_size:,} "
                f"(sub-batches of {INSERT_SUB_BATCH:,})..."
            )
            insert_elapsed = await bulk_insert(session, rows, args.chunk_size)
            rps = len(rows) / insert_elapsed if insert_elapsed > 0 else 0
            print(f"Total insert time: {insert_elapsed:.2f}s ({rps:,.0f} rows/s)")
            csv_rows.append(
                CsvRow(
                    run_id, ts, engine_name, args.rows,
                    "bulk_insert_seconds", f"{insert_elapsed:.4f}", "seconds", "", ""
                )
            )
            csv_rows.append(
                CsvRow(
                    run_id, ts, engine_name, args.rows,
                    "bulk_insert_rows_per_sec", f"{rps:.2f}", "rows_per_sec", "", ""
                )
            )

        row_count = await count_rows(session)
        reported_rows = row_count if args.skip_ingest else args.rows
        if args.skip_ingest:
            print(f"Rows in time_entries: {row_count:,}")
        csv_rows.append(
            CsvRow(
                run_id, ts, engine_name, reported_rows,
                "row_count", str(row_count), "count", "", ""
            )
        )

        if args.compress and engine_name == "timescale":
            await compress_old_chunks(session)

        if engine_name == "timescale":
            await session.commit()
            await ensure_daily_project_cagg(
                async_engine,
                refresh=not args.skip_ingest,
            )

        if args.id_index:
            await ensure_bench_id_index(session)
        try:
            params = {"user_id": SAMPLE_USER}
            await run_query_group(
                session, BENCHMARK_QUERIES, engine_name, params, args,
                run_id, ts, reported_rows, query_medians, csv_rows,
            )
            print(
                "\n  Queries with wide scans, compression, or continuous aggregates:"
            )
            await run_query_group(
                session, TIMESCALE_ADVANTAGE_QUERIES, engine_name, params, args,
                run_id, ts, reported_rows, query_medians, csv_rows,
            )
        finally:
            if args.id_index:
                await drop_bench_id_index(session)

    await async_engine.dispose()
    return EngineRunResult(engine_name, csv_rows, query_medians)


def write_csv(path: Path, rows: list[CsvRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "run_id",
                "timestamp",
                "engine",
                "rows",
                "metric",
                "value",
                "unit",
                "median_ms",
                "description",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r.run_id,
                    r.timestamp,
                    r.engine,
                    r.rows,
                    r.metric,
                    r.value,
                    r.unit,
                    r.median_ms,
                    r.description,
                ]
            )
    print(f"\nWrote CSV: {path}")


def print_comparison(
    timescale: dict[str, float],
    postgres: dict[str, float],
) -> None:
    advantage_ids = {q.query_id for q in TIMESCALE_ADVANTAGE_QUERIES}
    base = {k: v for k, v in timescale.items() if k not in advantage_ids}
    advantage = {k: v for k, v in timescale.items() if k in advantage_ids}
    base_postgres = {k: v for k, v in postgres.items() if k not in advantage_ids}
    advantage_postgres = {k: v for k, v in postgres.items() if k in advantage_ids}
    _print_comparison_block(
        "Comparison (postgres_ms / timescale_ms)",
        base,
        base_postgres,
    )
    _print_lookup_paradigm_comparison(timescale, postgres)
    _print_comparison_block(
        "Queries with wide scans, compression, or continuous aggregates "
        "(postgres_ms / timescale_ms)",
        advantage,
        advantage_postgres,
    )


def _print_lookup_paradigm_comparison(
    timescale: dict[str, float],
    postgres: dict[str, float],
) -> None:
    naive = "lookup_by_id"
    pk = "lookup_by_start_time_and_id"
    if naive not in timescale or pk not in timescale:
        return
    ts_naive = timescale[naive]
    ts_pk = timescale[pk]
    pg_naive = postgres.get(naive, 0.0)
    pg_pk = postgres.get(pk, 0.0)
    speedup = ts_naive / ts_pk if ts_pk > 0 else float("inf")
    print("\n=== Lookup paradigm (Timescale) ===")
    print(
        f"  {naive}: {ts_naive:.2f} ms  |  {pk}: {ts_pk:.2f} ms  "
        f"(~{speedup:.0f}x faster with PK + start_time on Timescale)"
    )
    print(
        f"  Same pair on Postgres: {naive} {pg_naive:.2f} ms  |  {pk} {pg_pk:.2f} ms"
    )


def _print_comparison_block(
    title: str,
    timescale: dict[str, float],
    postgres: dict[str, float],
) -> None:
    print(f"\n=== {title} ===")
    print(f"{'metric':<32} {'timescale_ms':>14} {'postgres_ms':>14} {'ratio':>10}")
    for key in sorted(set(timescale) | set(postgres)):
        ts_ms = timescale.get(key, 0.0)
        pg_ms = postgres.get(key, 0.0)
        ratio = pg_ms / ts_ms if ts_ms > 0 else float("inf")
        print(f"{key:<32} {ts_ms:>14.2f} {pg_ms:>14.2f} {ratio:>10.2f}x")


async def async_main() -> None:
    args = parse_args()
    if args.seed is not None:
        random.seed(args.seed)

    run_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).isoformat()

    engines: list[str]
    if args.db == "both":
        engines = ["timescale", "postgres"]
    else:
        engines = [args.db]

    if args.skip_ingest and args.truncate:
        print("Warning: --truncate ignored with --skip-ingest.")

    all_csv: list[CsvRow] = []
    results: dict[str, EngineRunResult] = {}
    shared_rows: list[dict] | None = None

    if len(engines) > 1 and not args.skip_ingest:
        print(f"Generating {args.rows:,} rows once for fair comparison...")
        gen_t0 = time.perf_counter()
        shared_rows = generate_rows(args.rows)
        gen_elapsed = time.perf_counter() - gen_t0
        print(f"Generation time: {gen_elapsed:.2f}s")
        all_csv.append(
            CsvRow(
                run_id, ts, "shared", args.rows,
                "data_generation_seconds", f"{gen_elapsed:.4f}", "seconds", "", ""
            )
        )

    for engine_name in engines:
        url = args.database_url or bench_url(engine_name)
        result = await run_engine_benchmark(
            engine_name, url, args, run_id, ts, shared_rows
        )
        results[engine_name] = result
        all_csv.extend(result.rows)

    if args.db == "both" and "timescale" in results and "postgres" in results:
        print_comparison(
            results["timescale"].query_medians,
            results["postgres"].query_medians,
        )

    csv_path = args.csv_out
    if csv_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        csv_path = str(ROOT / "results" / f"benchmark_compare_{stamp}.csv")
    write_csv(Path(csv_path), all_csv)


def main() -> None:
    asyncio.run(async_main())


if __name__ == "__main__":
    main()
