"""
transform-gold: Silver -> Gold
------------------------------
Builds the business tables the dashboard reads (Parquet in /data/gold, loaded into
PostgreSQL by the load stage):

  gold/fact_station_hour/month=YYYY-MM/data.parquet   station x hour: availability metrics + weather
  gold/fact_station_day/data.parquet                  station x day summary + daily weather
  gold/dim_station/data.parquet                       one row per station version (SCD type 2)
  gold/dim_weather_hour/data.parquet                  hourly weather with rain / temperature / wind bands
  gold/_quality/gold_report.json                      row counts and data checks

Metric definitions (Problem definition, section 1.4). Only IN_SERVICE snapshots count:
  empty                 num_bikes_available = 0
  full                  num_docks_available = 0
  pct_time_empty/full   share of the hour's 5-minute snapshots that are empty / full
  no e-bike             num_ebike_available = 0
  activity              sum of |change in bikes available| between consecutive snapshots of a
                        station (usage proxy, not a trip count). A change is not counted when the
                        two snapshots are more than 30 minutes apart, so data gaps (29 Sep -> 6 Oct)
                        never create fake activity.
  occupancy_rate        num_bikes_available / capacity, with the capacity valid at that moment
  fill_rate             num_bikes_available / (bikes + free docks): the same idea using the docks
                        that are working at that moment (capacity in the source changes often)

Hours without data (the 29 Sep -> 6 Oct gap) have no rows, so they are excluded from every
average by construction.

Safe to re-run: outputs are rebuilt in a temporary folder and swapped in.
Exit code 0 = success, 1 = failure.
"""
import glob
import json
import logging
import os
import shutil
import sys
from datetime import datetime, timezone

import polars as pl

logging.basicConfig(level=logging.INFO, format="%(asctime)s [transform-gold] %(levelname)s %(message)s")
log = logging.getLogger(__name__)

PIPELINE_VERSION = "transform-gold:0.1.0"
TZ = "Europe/Madrid"

DATA_DIR = os.getenv("DATA_DIR", "/data")
RUN_ID = os.getenv("RUN_ID", "manual__" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))
SILVER = os.path.join(DATA_DIR, "silver")
GOLD = os.path.join(DATA_DIR, "gold")

MAX_GAP_MINUTES = 30          # consecutive snapshots further apart than this are not compared
RAIN_THRESHOLD_MM = 0.1       # an hour with at least this much precipitation counts as "rainy"


# ---------------------------------------------------------------- helpers

def read_silver(table: str) -> pl.DataFrame:
    files = sorted(glob.glob(os.path.join(SILVER, table, "**", "*.parquet"), recursive=True))
    if not files:
        raise FileNotFoundError(f"No Silver data for '{table}' in {SILVER}. Run transform-silver first.")
    return pl.read_parquet(files).drop(["pipeline_version", "run_id"], strict=False)


def add_lineage(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_columns(pl.lit(PIPELINE_VERSION).alias("pipeline_version"), pl.lit(RUN_ID).alias("run_id"))


def write_table(df: pl.DataFrame, table: str, partition_by_month: str | None = None) -> None:
    """Write to gold/.tmp_<table>, then replace gold/<table> (makes re-runs safe)."""
    tmp, final = os.path.join(GOLD, f".tmp_{table}"), os.path.join(GOLD, table)
    if partition_by_month:
        months = df.select(pl.col(partition_by_month).dt.strftime("%Y-%m").unique().sort()).to_series()
        for month in months:
            y, m = map(int, month.split("-"))
            part = df.filter((pl.col(partition_by_month).dt.year() == y) & (pl.col(partition_by_month).dt.month() == m))
            os.makedirs(os.path.join(tmp, f"month={month}"), exist_ok=True)
            part.write_parquet(os.path.join(tmp, f"month={month}", "data.parquet"), compression="zstd")
    else:
        os.makedirs(tmp, exist_ok=True)
        df.write_parquet(os.path.join(tmp, "data.parquet"), compression="zstd")
    if os.path.exists(final):
        shutil.rmtree(final)
    os.rename(tmp, final)
    log.info("%s: %d rows", table, df.height)


def band(col: str, edges: list[float], labels: list[str]) -> pl.Expr:
    """Label a number by the first edge it is below; the last label is for values >= the last edge."""
    expr = pl.when(pl.col(col).is_null()).then(None)
    for edge, label in zip(edges, labels):
        expr = expr.when(pl.col(col) < edge).then(pl.lit(label))
    return expr.otherwise(pl.lit(labels[-1]))


# ---------------------------------------------------------------- dimensions

def build_dim_weather_hour() -> pl.DataFrame:
    w = read_silver("weather_hourly")
    return w.with_columns(
        is_rainy=pl.col("precipitation_mm") >= RAIN_THRESHOLD_MM,
        rain_band=band("precipitation_mm", [RAIN_THRESHOLD_MM, 2.5, 7.6], ["dry", "light", "moderate", "heavy"]),
        temperature_band=band("temperature_c", [15, 20, 25], ["cold (<15°C)", "mild (15-20°C)", "warm (20-25°C)", "hot (≥25°C)"]),
        wind_band=band("wind_speed_kmh", [10, 20, 30], ["calm (<10 km/h)", "breezy (10-20)", "windy (20-30)", "strong (≥30)"]),
    ).sort("hour_ts")


def build_dim_station() -> pl.DataFrame:
    s = read_silver("bicing_station")
    return s.with_columns(
        pl.col("valid_from").dt.convert_time_zone(TZ),
        pl.col("valid_to").dt.convert_time_zone(TZ),
        pl.col("version").cast(pl.Int16),
        station_version_key=(pl.col("station_id").cast(pl.Int64) * 1000 + pl.col("version")).cast(pl.Int64),
    ).sort(["station_id", "version"])


# ---------------------------------------------------------------- facts

def build_fact_station_hour(dim_station: pl.DataFrame, weather: pl.DataFrame, report: dict) -> pl.DataFrame:
    status = read_silver("bicing_status").select(
        "station_id", "snapshot_ts", "status", "num_bikes_available",
        "num_mechanical_available", "num_ebike_available", "num_docks_available",
    )
    report["status_rows_in"] = status.height
    report["status_rows_not_in_service"] = status.filter(pl.col("status") != "IN_SERVICE").height

    snaps = (
        status.filter(pl.col("status") == "IN_SERVICE")
        .sort(["station_id", "snapshot_ts"])
        .with_columns(
            gap_min=(pl.col("snapshot_ts") - pl.col("snapshot_ts").shift(1)).over("station_id").dt.total_minutes(),
            bikes_change=(pl.col("num_bikes_available").cast(pl.Int32)
                          - pl.col("num_bikes_available").shift(1).over("station_id").cast(pl.Int32)).abs(),
        )
        .with_columns(
            # Do not compare across data gaps (or the first snapshot of a station)
            activity=pl.when(pl.col("gap_min") <= MAX_GAP_MINUTES).then(pl.col("bikes_change")).otherwise(None),
            hour_ts=pl.col("snapshot_ts").dt.truncate("1h"),
        )
    )

    # Capacity (and station version) valid at the moment of each snapshot: as-of join on the SCD
    versions = dim_station.select("station_id", "valid_from", "capacity", "station_version_key").sort(["station_id", "valid_from"])
    snaps = snaps.sort("snapshot_ts")
    versions = versions.sort("valid_from")
    snaps = snaps.join_asof(versions, left_on="snapshot_ts", right_on="valid_from", by="station_id", strategy="backward")
    missing = snaps.filter(pl.col("station_version_key").is_null())
    if missing.height:   # snapshot before the station's first known version: use the first version
        first = versions.sort("valid_from").group_by("station_id").first().select("station_id", "capacity", "station_version_key")
        snaps = snaps.update(missing.drop("capacity", "station_version_key").join(first, on="station_id", how="left")
                             .select("station_id", "snapshot_ts", "capacity", "station_version_key"),
                             on=["station_id", "snapshot_ts"], how="left")
    report["snapshots_without_station_version"] = snaps.filter(pl.col("station_version_key").is_null()).height

    bikes, docks, cap = pl.col("num_bikes_available"), pl.col("num_docks_available"), pl.col("capacity")
    snaps = snaps.with_columns(
        is_empty=bikes == 0,
        is_full=docks == 0,
        no_ebike=pl.col("num_ebike_available") == 0,
        no_mechanical=pl.col("num_mechanical_available") == 0,
        occupancy_rate=pl.when(cap > 0).then(bikes / cap).otherwise(None),
        fill_rate=pl.when(bikes + docks > 0).then(bikes / (bikes + docks)).otherwise(None),
    )
    report["snapshots_bikes_above_capacity"] = snaps.filter(bikes > cap).height
    report["snapshots_bikes_plus_docks_above_capacity"] = snaps.filter(bikes + docks > cap).height

    fact = (
        snaps.group_by(["station_id", "hour_ts"])
        .agg(
            n_snapshots=pl.len().cast(pl.Int16),
            pct_time_empty=pl.col("is_empty").mean(),
            pct_time_full=pl.col("is_full").mean(),
            pct_time_no_ebike=pl.col("no_ebike").mean(),
            pct_time_no_mechanical=pl.col("no_mechanical").mean(),
            avg_bikes=pl.col("num_bikes_available").mean(),
            avg_ebikes=pl.col("num_ebike_available").mean(),
            avg_mechanical=pl.col("num_mechanical_available").mean(),
            avg_docks=pl.col("num_docks_available").mean(),
            min_bikes=pl.col("num_bikes_available").min(),
            max_bikes=pl.col("num_bikes_available").max(),
            activity=pl.col("activity").sum().cast(pl.Int32),
            avg_occupancy_rate=pl.col("occupancy_rate").mean(),
            avg_fill_rate=pl.col("fill_rate").mean(),
            capacity=pl.col("capacity").last(),
            station_version_key=pl.col("station_version_key").last(),
        )
        # Join on local clock time: when the clocks go back (25 Oct) 02:00 happens twice, but
        # Open-Meteo gives one reading for it, which both hours then share.
        .with_columns(clock_hour=pl.col("hour_ts").dt.replace_time_zone(None))
        .join(weather.select(pl.col("hour_ts").dt.replace_time_zone(None).alias("clock_hour"),
                             "temperature_c", "precipitation_mm", "rain_mm", "wind_speed_kmh",
                             "relative_humidity_pct", "weather_code", "is_rainy", "rain_band",
                             "temperature_band", "wind_band"),
              on="clock_hour", how="left")
        .drop("clock_hour")
        .with_columns(
            date=pl.col("hour_ts").dt.date(),
            hour_of_day=pl.col("hour_ts").dt.hour().cast(pl.Int8),
            weekday=pl.col("hour_ts").dt.weekday().cast(pl.Int8),          # 1 = Monday ... 7 = Sunday
            is_weekend=pl.col("hour_ts").dt.weekday() >= 6,
        )
        .sort(["hour_ts", "station_id"])
    )
    report["fact_hours_without_weather"] = fact.filter(pl.col("temperature_c").is_null()).height
    return fact


def build_fact_station_day(fact: pl.DataFrame, weather: pl.DataFrame) -> pl.DataFrame:
    n = pl.col("n_snapshots").cast(pl.Float64)

    def weighted(col: str) -> pl.Expr:   # daily share = snapshot-weighted mean of the hourly shares
        return ((pl.col(col) * n).sum() / n.sum()).alias(col)

    daily_weather = weather.with_columns(date=pl.col("hour_ts").dt.date()).group_by("date").agg(
        temperature_mean_c=pl.col("temperature_c").mean(),
        temperature_max_c=pl.col("temperature_c").max(),
        precipitation_total_mm=pl.col("precipitation_mm").sum(),
        rainy_hours=pl.col("is_rainy").sum().cast(pl.Int16),
        wind_max_kmh=pl.col("wind_speed_kmh").max(),
    )
    return (
        fact.group_by(["station_id", "date"])
        .agg(
            weighted("pct_time_empty"), weighted("pct_time_full"),
            weighted("pct_time_no_ebike"), weighted("pct_time_no_mechanical"),
            weighted("avg_occupancy_rate"), weighted("avg_fill_rate"),
            n_snapshots=pl.col("n_snapshots").sum().cast(pl.Int32),
            hours_with_data=pl.len().cast(pl.Int16),
            activity=pl.col("activity").sum(),
        )
        .join(daily_weather, on="date", how="left")
        .with_columns(weekday=pl.col("date").dt.weekday().cast(pl.Int8), is_weekend=pl.col("date").dt.weekday() >= 6)
        .sort(["date", "station_id"])
    )


# ---------------------------------------------------------------- main

def main() -> int:
    log.info("Run %s, version %s", RUN_ID, PIPELINE_VERSION)
    os.makedirs(GOLD, exist_ok=True)
    for leftover in glob.glob(os.path.join(GOLD, ".tmp_*")):
        shutil.rmtree(leftover)

    report = {"run_id": RUN_ID, "pipeline_version": PIPELINE_VERSION,
              "created_at": datetime.now(timezone.utc).isoformat()}
    try:
        weather = build_dim_weather_hour()
        dim_station = build_dim_station()
        fact = build_fact_station_hour(dim_station, weather, report)
        daily = build_fact_station_day(fact, weather)

        write_table(add_lineage(weather), "dim_weather_hour")
        write_table(add_lineage(dim_station), "dim_station")
        write_table(add_lineage(fact), "fact_station_hour", partition_by_month="hour_ts")
        write_table(add_lineage(daily), "fact_station_day")
    except Exception:
        log.exception("transform-gold failed")
        return 1

    total_n = fact["n_snapshots"].cast(pl.Float64).sum()
    report.update({
        "rows": {"fact_station_hour": fact.height, "fact_station_day": daily.height,
                 "dim_station": dim_station.height, "dim_weather_hour": weather.height},
        "stations": fact["station_id"].n_unique(),
        "hours_with_data": fact["hour_ts"].n_unique(),
        # City-wide figures, for a quick check against the profiling (empty ~13.6 %, full ~3 %, no e-bike ~33 %)
        "overall_pct_time_empty": float((fact["pct_time_empty"] * fact["n_snapshots"]).sum() / total_n),
        "overall_pct_time_full": float((fact["pct_time_full"] * fact["n_snapshots"]).sum() / total_n),
        "overall_pct_time_no_ebike": float((fact["pct_time_no_ebike"] * fact["n_snapshots"]).sum() / total_n),
        "total_activity": int(fact["activity"].sum()),
    })
    os.makedirs(os.path.join(GOLD, "_quality"), exist_ok=True)
    with open(os.path.join(GOLD, "_quality", "gold_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    log.info("Done. Empty %.1f %%, full %.1f %%, no e-bike %.1f %% of IN_SERVICE time",
             100 * report["overall_pct_time_empty"], 100 * report["overall_pct_time_full"],
             100 * report["overall_pct_time_no_ebike"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
