"""
Alternative dashboard API (/api/v2), following the design in docs/Dishboard.docx
--------------------------------------------------------------------------------
Two views share one filter bar:
  View 1  Rebalancing operations   (Q1 where, Q2 when, Q5 priorities)
  View 2  Weather & fleet analytics (Q3 weather, Q4 bike type)

Every endpoint reads fact_station_hour (joined to the current dim_station row) and takes the
same filters. Rates are snapshot-weighted means: SUM(rate * n_snapshots) / SUM(n_snapshots),
so an hour with 6 valid snapshots counts half as much as one with 12. Hours with no data
(e.g. 29 Sep - 6 Oct) have no rows, so they never enter a denominator.

Bands follow the design document, computed here from the raw weather columns:
  time slot    night 00-06, morning peak 07-10, midday 11-15, evening peak 16-20, late 21-23
  rain         dry (< 0.1 mm/h), light (0.1-2.0), heavy (> 2.0)              [precipitation]
  wind         calm (< 15 km/h), moderate (15-25), high (> 25)
  temperature  < 15, 15-20, 20-25, >= 25 degC
  altitude     low (< 25 m), mid (25-75 m), high (> 75 m)
  weather profile  dry (no rain, no high wind), rainy, windy (high wind, dry), rain + wind
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query

router = APIRouter(prefix="/api/v2", tags=["v2: alternative dashboard"])

SLOTS = {"night": (0, 6), "morning": (7, 10), "midday": (11, 15), "evening": (16, 20), "late": (21, 23)}

RAIN = ("(CASE WHEN COALESCE(f.precipitation_mm, 0) < 0.1 THEN 'dry' "
        "WHEN f.precipitation_mm <= 2.0 THEN 'light' ELSE 'heavy' END)")
HIGH_WIND = "(COALESCE(f.wind_speed_kmh, 0) > 25)"
TEMP = ("(CASE WHEN f.temperature_c IS NULL THEN NULL WHEN f.temperature_c < 15 THEN 'lt15' "
        "WHEN f.temperature_c < 20 THEN '15_20' WHEN f.temperature_c < 25 THEN '20_25' ELSE 'ge25' END)")
ALTITUDE = ("(CASE WHEN s.altitude IS NULL THEN NULL WHEN s.altitude < 25 THEN 'low' "
            "WHEN s.altitude <= 75 THEN 'mid' ELSE 'high' END)")
PROFILES = {
    "any": "TRUE",
    "dry": f"{RAIN} = 'dry' AND NOT {HIGH_WIND}",
    "rainy": f"{RAIN} <> 'dry' AND NOT {HIGH_WIND}",
    "windy": f"{RAIN} = 'dry' AND {HIGH_WIND}",
    "rain_wind": f"{RAIN} <> 'dry' AND {HIGH_WIND}",
}
FROM = "FROM fact_station_hour f JOIN dim_station s ON s.station_id = f.station_id AND s.is_current"


def w(expr: str) -> str:
    """Snapshot-weighted mean of a rate expression."""
    return f"SUM(({expr}) * f.n_snapshots) / NULLIF(SUM(f.n_snapshots), 0)"


RATES = f"""{w('f.pct_time_empty')} AS pct_time_empty,
            {w('f.pct_time_full')} AS pct_time_full,
            {w('f.pct_time_empty + f.pct_time_full')} AS pct_time_failure,
            {w('f.pct_time_no_ebike')} AS pct_time_no_ebike,
            {w('f.pct_time_no_mechanical')} AS pct_time_no_mechanical,
            AVG(f.activity)::float AS activity"""


def filters(
    slot: Literal["all", "night", "morning", "midday", "evening", "late"] = "all",
    day: Literal["all", "weekday", "weekend"] = "all",
    weather: Literal["any", "dry", "rainy", "windy", "rain_wind"] = "any",
    district: str = Query("all", max_length=80),
    month: str = Query("all", pattern=r"^(all|\d{4}-\d{2})$"),
    weekday: int | None = Query(None, ge=1, le=7, description="1 = Monday; overrides day"),
    hour: int | None = Query(None, ge=0, le=23, description="Overrides slot"),
) -> dict:
    return {"slot": slot, "day": day, "weather": weather, "district": district, "month": month,
            "weekday": weekday, "hour": hour}


def where(fl: dict, skip: tuple[str, ...] = ()) -> tuple[str, dict]:
    """WHERE clause for the filters, leaving out the ones named in skip."""
    conds, params = ["TRUE"], {}
    if "time" not in skip:
        if fl["hour"] is not None:
            conds.append("f.hour_of_day = %(hour)s")
            params["hour"] = fl["hour"]
        elif fl["slot"] != "all":
            conds.append("f.hour_of_day BETWEEN %(h_lo)s AND %(h_hi)s")
            params["h_lo"], params["h_hi"] = SLOTS[fl["slot"]]
        if fl["weekday"] is not None:
            conds.append("f.weekday = %(weekday)s")
            params["weekday"] = fl["weekday"]
        elif fl["day"] != "all":
            conds.append("f.is_weekend = %(weekend)s")
            params["weekend"] = fl["day"] == "weekend"
    if "weather" not in skip:
        conds.append(PROFILES[fl["weather"]])
    if "district" not in skip and fl["district"] != "all":
        conds.append("s.district_name = %(district)s")
        params["district"] = fl["district"]
    if fl["month"] != "all":
        conds.append("f.date >= to_date(%(month)s, 'YYYY-MM') "
                     "AND f.date < to_date(%(month)s, 'YYYY-MM') + INTERVAL '1 month'")
        params["month"] = fl["month"]
    return "WHERE " + " AND ".join(conds), params


def _query(sql: str, params: dict | None = None) -> list[dict]:
    from .main import query  # imported here to avoid a circular import
    return query(sql, params)


# ---------------------------------------------------------------- shared

@router.get("/meta")
def meta():
    """Options for the filter bar."""
    districts = _query("SELECT DISTINCT district_name FROM dim_station "
                       "WHERE is_current AND district_name IS NOT NULL ORDER BY 1")
    months = _query("SELECT DISTINCT to_char(date, 'YYYY-MM') AS month FROM fact_station_day ORDER BY 1")
    return {"districts": [r["district_name"] for r in districts],
            "months": [r["month"] for r in months],
            "slots": {k: f"{lo:02d}:00-{hi:02d}:59" for k, (lo, hi) in SLOTS.items()}}


@router.get("/kpis")
def kpis(fl: dict = Depends(filters)):
    """Headline rates for the current selection, and for the whole period as a baseline."""
    wh, p = where(fl)
    sel = _query(f"SELECT {RATES}, COUNT(DISTINCT f.station_id) AS stations, "
                 f"COUNT(DISTINCT f.hour_ts) AS hours {FROM} {wh}", p)[0]
    return {"selection": sel, "baseline": _baseline()}


_BASELINE: dict = {}


def _baseline() -> dict:
    """Whole-period rates, recomputed only when a new load has run."""
    run = _query("SELECT MAX(finished_at)::text AS t FROM etl_run_log")[0]["t"]
    if _BASELINE.get("run") != run:
        _BASELINE["run"] = run
        _BASELINE["rates"] = _query(f"SELECT {RATES}, COUNT(DISTINCT f.station_id) AS stations {FROM}")[0]
    return _BASELINE["rates"]


# ---------------------------------------------------------------- view 1: operations

@router.get("/stations")
def stations(fl: dict = Depends(filters)):
    """Q1 Where? One row per station for the map."""
    wh, p = where(fl)
    return _query(f"""
        SELECT s.station_id, s.name, s.district_name, s.neighbourhood_name, s.lat, s.lon,
               s.capacity, s.altitude, {RATES},
               AVG(f.avg_occupancy_rate)::float AS avg_occupancy_rate, COUNT(*) AS hours
        {FROM} {wh}
        GROUP BY s.station_id, s.name, s.district_name, s.neighbourhood_name, s.lat, s.lon,
                 s.capacity, s.altitude
        ORDER BY s.station_id""", p)


@router.get("/priorities")
def priorities(fl: dict = Depends(filters),
               sort: Literal["score", "empty", "full"] = "score",
               limit: int = Query(20, ge=1, le=100)):
    """Q5 Top stations to rebalance.

    score = max(% empty, % full) * (1 + station activity / city activity), so a busy station
    that fails as often as a quiet one ranks higher. Action: refill if empty >= full, else clear.
    """
    wh, p = where(fl)
    order = {"score": "score", "empty": "pct_time_empty", "full": "pct_time_full"}[sort]
    rows = _query(f"""
        WITH st AS (
            SELECT s.station_id, s.name, s.district_name, s.neighbourhood_name, s.lat, s.lon,
                   s.capacity, {RATES}, SUM(f.activity) AS activity_sum, COUNT(*) AS hours
            {FROM} {wh}
            GROUP BY s.station_id, s.name, s.district_name, s.neighbourhood_name, s.lat, s.lon, s.capacity
            HAVING COUNT(*) >= 2),
        city AS (SELECT SUM(activity_sum)::float / NULLIF(SUM(hours), 0) AS activity FROM st)
        SELECT st.station_id, st.name, st.district_name, st.neighbourhood_name, st.lat, st.lon,
               st.capacity, st.pct_time_empty, st.pct_time_full, st.pct_time_failure,
               st.activity, st.hours, city.activity AS city_activity,
               GREATEST(st.pct_time_empty, st.pct_time_full)
                 * (1 + st.activity / NULLIF(city.activity, 0)) AS score,
               CASE WHEN st.pct_time_empty >= st.pct_time_full THEN 'refill' ELSE 'clear' END AS action
        FROM st, city
        ORDER BY {order} DESC NULLS LAST, st.station_id
        LIMIT %(limit)s""", {**p, "limit": limit})
    return {"sort": sort, "city_activity": rows[0]["city_activity"] if rows else None, "stations": rows}


@router.get("/heatmap")
def heatmap(fl: dict = Depends(filters)):
    """Q2 When? Weekday x hour. Uses district, weather and month; the time filters are the axes."""
    wh, p = where(fl, skip=("time",))
    return _query(f"""
        SELECT f.weekday, f.hour_of_day, {RATES}, COUNT(DISTINCT f.date) AS days
        {FROM} {wh}
        GROUP BY f.weekday, f.hour_of_day ORDER BY f.weekday, f.hour_of_day""", p)


# ---------------------------------------------------------------- view 2: weather & fleet

@router.get("/weather")
def weather(fl: dict = Depends(filters)):
    """Q3 Weather. Rain bands plus a high-wind group, and temperature bands.
    Uses time slot, day, district and month; the weather filter is what is being compared."""
    wh, p = where(fl, skip=("weather",))
    rain = _query(f"""
        SELECT {RAIN} AS band, {RATES}, COUNT(DISTINCT f.hour_ts) AS hours
        {FROM} {wh} GROUP BY 1""", p)
    wind = _query(f"""
        SELECT 'high_wind' AS band, {RATES}, COUNT(DISTINCT f.hour_ts) AS hours
        {FROM} {wh} AND {HIGH_WIND}""", p)
    temp = _query(f"""
        SELECT {TEMP} AS band, {RATES}, COUNT(DISTINCT f.hour_ts) AS hours
        {FROM} {wh} AND f.temperature_c IS NOT NULL GROUP BY 1""", p)
    rain_order = ["dry", "light", "heavy", "high_wind"]
    temp_order = ["lt15", "15_20", "20_25", "ge25"]
    rain_rows = {r["band"]: r for r in rain + [r for r in wind if r["hours"]]}
    temp_rows = {r["band"]: r for r in temp}
    return {"rain_wind": [rain_rows[b] for b in rain_order if b in rain_rows],
            "temperature": [temp_rows[b] for b in temp_order if b in temp_rows]}


@router.get("/fleet")
def fleet(fl: dict = Depends(filters)):
    """Q4 Bike type. Hourly curve (all hours, so the slot filter is not applied), and the
    breakdown by station altitude and by district."""
    wh_h, p_h = where(fl, skip=("time",))
    if fl["weekday"] is not None or fl["day"] != "all":   # keep the day filter for the curve
        wh_h += " AND " + ("f.weekday = %(weekday)s" if fl["weekday"] is not None
                           else "f.is_weekend = %(weekend)s")
        p_h.update({"weekday": fl["weekday"], "weekend": fl["day"] == "weekend"})
    hourly = _query(f"""
        SELECT f.hour_of_day, {RATES} {FROM} {wh_h}
        GROUP BY f.hour_of_day ORDER BY f.hour_of_day""", p_h)
    wh, p = where(fl)
    altitude = _query(f"""
        SELECT {ALTITUDE} AS band, {RATES}, COUNT(DISTINCT f.station_id) AS stations
        {FROM} {wh} AND s.altitude IS NOT NULL GROUP BY 1""", p)
    alt_order = {"low": 0, "mid": 1, "high": 2}
    wh_d, p_d = where(fl, skip=("district",))
    districts = _query(f"""
        SELECT s.district_name AS band, {RATES}, COUNT(DISTINCT f.station_id) AS stations
        {FROM} {wh_d} AND s.district_name IS NOT NULL
        GROUP BY 1 ORDER BY pct_time_no_ebike DESC""", p_d)
    return {"hourly": hourly,
            "altitude": sorted(altitude, key=lambda r: alt_order[r["band"]]),
            "districts": districts}
