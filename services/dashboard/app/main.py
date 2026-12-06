"""
dashboard: FastAPI back end + static JavaScript front end
---------------------------------------------------------
Reads only the Gold tables and views in PostgreSQL (created by the load stage) and serves:

  GET /                    the dashboard (static/index.html)
  GET /api/health          database reachable?
  GET /api/summary         city-wide headline numbers, period, data gaps
  GET /api/stations        1. Where?   one row per station (map)
  GET /api/districts       1. Where?   one row per district
  GET /api/heatmap         2. When?    weekday x hour
  GET /api/weather         3. Weather  by rain / temperature / wind band
  GET /api/bike-type       4. Bike type: no e-bike vs no mechanical bike, by hour of day
  GET /api/priorities      5. Priorities: top N stations for a time slot and weather condition

  GET /v2                  alternative dashboard (design in docs/Dishboard.docx); its API is /api/v2/*, see v2.py

Interactive API docs: /docs
"""
import os
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

VERSION = "dashboard:0.2.1"
STATIC_DIR = os.path.join(os.path.dirname(__file__), "..", "static")

CONNINFO = (
    f"host={os.getenv('POSTGRES_HOST', 'postgres')} port={os.getenv('POSTGRES_PORT', '5432')} "
    f"dbname={os.getenv('POSTGRES_DB', 'bicing')} user={os.getenv('POSTGRES_USER', 'bicing')} "
    f"password={os.getenv('POSTGRES_PASSWORD', '')}"
)
pool = ConnectionPool(CONNINFO, min_size=1, max_size=5, open=False,
                      kwargs={"row_factory": dict_row, "autocommit": True})


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool.open(wait=False)          # don't block start-up if the database is still starting
    yield
    pool.close()


app = FastAPI(title="Bicing availability dashboard", version=VERSION, lifespan=lifespan)


def query(sql: str, params: dict | None = None) -> list[dict]:
    try:
        with pool.connection(timeout=10) as conn:
            return conn.execute(sql, params or {}).fetchall()
    except Exception as e:  # database down, or the pipeline has not loaded the tables yet
        raise HTTPException(status_code=503, detail=f"Database not ready: {type(e).__name__}: {e}") from e


# ---------------------------------------------------------------- API

@app.get("/api/health")
def health():
    query("SELECT 1")
    return {"status": "ok", "version": VERSION}


@app.get("/api/summary")
def summary():
    totals = query("""
        SELECT SUM(pct_time_empty * n_snapshots)         / SUM(n_snapshots) AS pct_time_empty,
               SUM(pct_time_full * n_snapshots)          / SUM(n_snapshots) AS pct_time_full,
               SUM(pct_time_no_ebike * n_snapshots)      / SUM(n_snapshots) AS pct_time_no_ebike,
               SUM(pct_time_no_mechanical * n_snapshots) / SUM(n_snapshots) AS pct_time_no_mechanical,
               COUNT(DISTINCT station_id) AS stations,
               COUNT(DISTINCT hour_ts)    AS hours_with_data,
               MIN(hour_ts) AS first_hour, MAX(hour_ts) AS last_hour
        FROM fact_station_hour""")[0]
    # Periods longer than 2 hours with no data at all (e.g. 29 Sep -> 6 Oct)
    gaps = query("""
        SELECT prev_hour AS last_hour_before, hour_ts AS first_hour_after,
               EXTRACT(EPOCH FROM hour_ts - prev_hour) / 3600 - 1 AS hours_missing
        FROM (SELECT hour_ts, LAG(hour_ts) OVER (ORDER BY hour_ts) AS prev_hour
              FROM (SELECT DISTINCT hour_ts FROM fact_station_hour) h) x
        WHERE hour_ts - prev_hour > INTERVAL '2 hours'
        ORDER BY hour_ts""")
    last_run = query("SELECT run_id, MAX(finished_at) AS loaded_at FROM etl_run_log "
                     "GROUP BY run_id ORDER BY loaded_at DESC LIMIT 1")
    return {**totals, "gaps": gaps, "last_run": last_run[0] if last_run else None}


@app.get("/api/stations")
def stations():
    return query("""SELECT station_id, name, address, district_name, neighbourhood_name, lat, lon, capacity,
                           pct_time_empty, pct_time_full, pct_time_no_ebike, pct_time_no_mechanical,
                           avg_activity_per_hour
                    FROM v_station_availability ORDER BY station_id""")


@app.get("/api/districts")
def districts():
    return query("SELECT * FROM v_district_availability ORDER BY pct_time_empty DESC")


@app.get("/api/heatmap")
def heatmap():
    return query("""SELECT weekday, hour_of_day, pct_time_empty, pct_time_full, pct_time_no_ebike,
                           avg_activity_per_station_hour, days_with_data
                    FROM v_heatmap_hour_weekday ORDER BY weekday, hour_of_day""")


@app.get("/api/weather")
def weather():
    rows = query("SELECT * FROM v_weather_impact")
    order = {  # show bands in their natural order, not alphabetically
        "dry": 0, "light": 1, "moderate": 2, "heavy": 3,
        "cold (<15°C)": 0, "mild (15-20°C)": 1, "warm (20-25°C)": 2, "hot (≥25°C)": 3,
        "calm (<10 km/h)": 0, "breezy (10-20)": 1, "windy (20-30)": 2, "strong (≥30)": 3,
    }
    out: dict[str, list] = {}
    for r in sorted(rows, key=lambda r: order.get(r["band"], 9)):
        out.setdefault(r["factor"], []).append(r)
    return out


@app.get("/api/bike-type")
def bike_type():
    return query("""SELECT hour_of_day,
                           SUM(pct_time_no_ebike * n_snapshots)      / SUM(n_snapshots) AS pct_time_no_ebike,
                           SUM(pct_time_no_mechanical * n_snapshots) / SUM(n_snapshots) AS pct_time_no_mechanical,
                           SUM(pct_time_empty * n_snapshots)         / SUM(n_snapshots) AS pct_time_empty
                    FROM fact_station_hour GROUP BY hour_of_day ORDER BY hour_of_day""")


@app.get("/api/priorities")
def priorities(
    hour: int = Query(8, ge=0, le=23, description="Hour of day, 0-23 (local time)"),
    day: Literal["weekday", "weekend", "all"] = "weekday",
    weather: Literal["any", "dry", "rainy"] = "any",
    risk: Literal["either", "empty", "full"] = "either",
    limit: int = Query(20, ge=1, le=100),
):
    order_by = {"either": "pct_time_empty_or_full", "empty": "pct_time_empty", "full": "pct_time_full"}[risk]
    rows = query(f"""
        SELECT f.station_id, s.name, s.district_name, s.neighbourhood_name, s.lat, s.lon, s.capacity,
               SUM(f.pct_time_empty * f.n_snapshots) / SUM(f.n_snapshots)                     AS pct_time_empty,
               SUM(f.pct_time_full * f.n_snapshots)  / SUM(f.n_snapshots)                     AS pct_time_full,
               SUM((f.pct_time_empty + f.pct_time_full) * f.n_snapshots) / SUM(f.n_snapshots) AS pct_time_empty_or_full,
               SUM(f.pct_time_no_ebike * f.n_snapshots) / SUM(f.n_snapshots)                  AS pct_time_no_ebike,
               AVG(f.avg_bikes) AS avg_bikes,
               COUNT(*) AS hours_observed
        FROM fact_station_hour f
        JOIN dim_station s ON s.station_id = f.station_id AND s.is_current
        WHERE f.hour_of_day = %(hour)s
          AND (%(day)s = 'all' OR f.is_weekend = (%(day)s = 'weekend'))
          AND (%(weather)s = 'any' OR f.is_rainy = (%(weather)s = 'rainy'))
        GROUP BY f.station_id, s.name, s.district_name, s.neighbourhood_name, s.lat, s.lon, s.capacity
        HAVING COUNT(*) >= 2
        ORDER BY {order_by} DESC, f.station_id
        LIMIT %(limit)s""", {"hour": hour, "day": day, "weather": weather, "limit": limit})
    slot_hours = query("""SELECT COUNT(DISTINCT hour_ts) AS n FROM fact_station_hour f
                          WHERE f.hour_of_day = %(hour)s
                            AND (%(day)s = 'all' OR f.is_weekend = (%(day)s = 'weekend'))
                            AND (%(weather)s = 'any' OR f.is_rainy = (%(weather)s = 'rainy'))""",
                       {"hour": hour, "day": day, "weather": weather})[0]["n"]
    return {"filters": {"hour": hour, "day": day, "weather": weather, "risk": risk},
            "hours_matching": slot_hours, "stations": rows}


# ---------------------------------------------------------------- front end

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/v2", include_in_schema=False)
def index_v2():
    return FileResponse(os.path.join(STATIC_DIR, "v2", "index.html"))


from .v2 import router as v2_router  # noqa: E402  (v2 imports query from this module)

app.include_router(v2_router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
