"""
load: Gold -> PostgreSQL (TimescaleDB)
--------------------------------------
1. Waits for PostgreSQL, then applies the numbered SQL migrations in MIGRATIONS_DIR that have
   not run yet (recorded in schema_migrations).
2. Loads every Gold table with an idempotent upsert: COPY the Parquet rows into a temporary
   staging table, then INSERT ... ON CONFLICT (primary key) DO UPDATE. Re-running the stage
   updates rows instead of duplicating them.
3. Checks that the number of rows tagged with this RUN_ID equals the number of Parquet rows,
   and records each table in etl_run_log.

Exit code 0 = success, 1 = failure.
"""
import glob
import io
import logging
import os
import sys
import time
from datetime import datetime, timezone

import polars as pl
import psycopg

logging.basicConfig(level=logging.INFO, format="%(asctime)s [load] %(levelname)s %(message)s")
log = logging.getLogger(__name__)

PIPELINE_VERSION = "load:0.1.0"
DATA_DIR = os.getenv("DATA_DIR", "/data")
GOLD = os.path.join(DATA_DIR, "gold")
MIGRATIONS_DIR = os.getenv("MIGRATIONS_DIR", "/migrations")
RUN_ID = os.getenv("RUN_ID", "manual__" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))

DB = dict(
    host=os.getenv("POSTGRES_HOST", "postgres"),
    port=int(os.getenv("POSTGRES_PORT", "5432")),
    user=os.getenv("POSTGRES_USER", "bicing"),
    password=os.getenv("POSTGRES_PASSWORD", ""),
    dbname=os.getenv("POSTGRES_DB", "bicing"),
)

# Gold table -> primary key columns. Order matters: dimensions before facts (foreign keys).
TABLES = {
    "dim_station": ["station_version_key"],
    "dim_weather_hour": ["hour_ts"],
    "fact_station_hour": ["station_id", "hour_ts"],
    "fact_station_day": ["station_id", "date"],
}


def connect(retries: int = 30, wait_s: float = 2.0) -> psycopg.Connection:
    """PostgreSQL may still be starting when this container starts: retry for about a minute."""
    for attempt in range(1, retries + 1):
        try:
            # autocommit: each "with conn.transaction()" block is then a real transaction that
            # commits on success (without it, the blocks are only savepoints of one big transaction)
            return psycopg.connect(**DB, connect_timeout=5, autocommit=True)
        except psycopg.OperationalError as e:
            log.info("PostgreSQL not ready (attempt %d/%d): %s", attempt, retries, str(e).strip().splitlines()[0])
            time.sleep(wait_s)
    raise RuntimeError(f"Could not connect to PostgreSQL at {DB['host']}:{DB['port']}")


def apply_migrations(conn: psycopg.Connection) -> None:
    files = sorted(glob.glob(os.path.join(MIGRATIONS_DIR, "[0-9][0-9][0-9]_*.sql")))
    if not files:
        raise FileNotFoundError(f"No migrations found in {MIGRATIONS_DIR}")
    with conn.transaction():
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                            version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    for path in files:
        version = os.path.basename(path)
        if version in applied:
            continue
        with open(path, encoding="utf-8") as f:
            sql = f.read()
        with conn.transaction():          # a failing migration leaves nothing half-applied
            conn.execute(sql)
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
        log.info("Applied migration %s", version)
    log.info("Schema up to date (%d migrations)", len(files))


def to_csv(df: pl.DataFrame) -> bytes:
    """Timestamps as UTC with an explicit offset, so PostgreSQL stores the exact instant."""
    out = df.with_columns([
        pl.col(c).dt.convert_time_zone("UTC").dt.strftime("%Y-%m-%d %H:%M:%S+00")
        for c, t in df.schema.items() if isinstance(t, pl.Datetime)
    ])
    buf = io.BytesIO()
    out.write_csv(buf, null_value="")
    return buf.getvalue()


def upsert(conn: psycopg.Connection, table: str, keys: list[str], df: pl.DataFrame) -> None:
    cols = df.columns
    col_list = ", ".join(cols)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in keys)
    with conn.transaction():
        conn.execute(f"CREATE TEMP TABLE stg (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
        with conn.cursor().copy(f"COPY stg ({col_list}) FROM STDIN WITH (FORMAT csv, HEADER true)") as copy:
            copy.write(to_csv(df))
        conn.execute(f"INSERT INTO {table} ({col_list}) SELECT {col_list} FROM stg "
                     f"ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates}")


def load_table(conn: psycopg.Connection, table: str, keys: list[str]) -> int:
    files = sorted(glob.glob(os.path.join(GOLD, table, "**", "*.parquet"), recursive=True))
    if not files:
        raise FileNotFoundError(f"No Gold data for '{table}' in {GOLD}. Run transform-gold first.")
    total = 0
    for path in files:                    # one file (month) at a time keeps memory low
        df = pl.read_parquet(path).with_columns(pl.lit(RUN_ID).alias("run_id"))
        upsert(conn, table, keys, df)
        total += df.height
        log.info("%s: upserted %d rows from %s", table, df.height, os.path.relpath(path, GOLD))

    loaded = conn.execute(f"SELECT count(*) FROM {table} WHERE run_id = %s", (RUN_ID,)).fetchone()[0]
    if loaded != total:
        raise RuntimeError(f"{table}: {total} rows in Gold but {loaded} rows in PostgreSQL for run {RUN_ID}")
    with conn.transaction():
        conn.execute("""INSERT INTO etl_run_log (run_id, stage, pipeline_version, table_name, rows_loaded)
                        VALUES (%s, 'load', %s, %s, %s)
                        ON CONFLICT (run_id, stage, table_name)
                        DO UPDATE SET rows_loaded = EXCLUDED.rows_loaded, finished_at = now()""",
                     (RUN_ID, PIPELINE_VERSION, table, total))
    return total


def main() -> int:
    log.info("Run %s, version %s, database %s@%s/%s", RUN_ID, PIPELINE_VERSION, DB["user"], DB["host"], DB["dbname"])
    try:
        with connect() as conn:
            apply_migrations(conn)
            counts = {t: load_table(conn, t, k) for t, k in TABLES.items()}
    except Exception:
        log.exception("load failed")
        return 1
    log.info("Done: %s", ", ".join(f"{t} {n}" for t, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
