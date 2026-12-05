"""
transform-silver: Bronze -> Silver
----------------------------------
Reads the newest ingest_date folder of each Bronze source and writes clean,
typed Parquet tables to /data/silver:

  silver/bicing_status/month=YYYY-MM/data.parquet   5-minute snapshots, one row per
                                                    (station_id, last_reported)
  silver/bicing_station/data.parquet                station attributes, one row per
                                                    station *version* (slowly changing dimension)
  silver/weather_hourly/month=YYYY-MM/data.parquet  hourly weather
  silver/_quality/silver_report.json                row counts, removed rows, data gaps

What it does (requirements of the "Transform" stage):
  - removes duplicates          (station_id, last_reported) in status; repeated station info
  - normalises text             Unicode NFC, trims/collapses whitespace, upper-case names,
                                strips URLs, splits district / neighbourhood
  - converts timestamps         Unix seconds (UTC) -> Europe/Madrid
  - filters invalid records     missing keys, negative counts, outside START_DATE..END_DATE
  - language filter / GDPR      not applicable (no free text, no personal data)

Safe to re-run: every output folder is rebuilt from scratch in a temporary folder and then
swapped in. Exit code 0 = success, 1 = failure.
"""
import glob
import json
import logging
import os
import re
import shutil
import sys
import unicodedata
from datetime import date, datetime, timezone

import polars as pl

logging.basicConfig(level=logging.INFO, format="%(asctime)s [transform-silver] %(levelname)s %(message)s")
log = logging.getLogger(__name__)

PIPELINE_VERSION = "transform-silver:0.1.0"
TZ = "Europe/Madrid"

DATA_DIR = os.getenv("DATA_DIR", "/data")
START_DATE = os.getenv("START_DATE", "2026-09-01")
END_DATE = os.getenv("END_DATE", "2026-10-31")
RUN_ID = os.getenv("RUN_ID", "manual__" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))

BRONZE = os.path.join(DATA_DIR, "bronze")
SILVER = os.path.join(DATA_DIR, "silver")

# A gap between two consecutive snapshots longer than this is reported as missing data
GAP_THRESHOLD_MINUTES = 30

# Official names of Barcelona's 10 districts. The source writes them without spaces
# ("CiutatVella", "SantMartí", "Sarrià-StGervasi"), so we map by district code instead.
DISTRICTS = {
    1: "Ciutat Vella", 2: "Eixample", 3: "Sants-Montjuïc", 4: "Les Corts",
    5: "Sarrià-Sant Gervasi", 6: "Gràcia", 7: "Horta-Guinardó", 8: "Nou Barris",
    9: "Sant Andreu", 10: "Sant Martí",
}

STATUS_COLUMNS = {
    "station_id": pl.Int64,
    "num_bikes_available": pl.Int64,
    "num_bikes_available_types.mechanical": pl.Int64,
    "num_bikes_available_types.ebike": pl.Int64,
    "num_docks_available": pl.Int64,
    "status": pl.Utf8,
    "is_charging_station": pl.Utf8,
    "is_installed": pl.Int64,
    "is_renting": pl.Int64,
    "is_returning": pl.Int64,
    "last_reported": pl.Int64,
    "last_updated": pl.Int64,
}

# Station attributes whose change creates a new version of the station
STATION_ATTRIBUTES = [
    "name", "physical_configuration", "lat", "lon", "altitude", "address",
    "cross_street", "post_code", "capacity", "is_charging_station", "nearby_distance",
]

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
SPACES_RE = re.compile(r"\s+")


# ---------------------------------------------------------------- helpers

def latest_ingest_dir(source: str) -> str:
    """Bronze is immutable and keeps every download; use the newest ingest_date folder."""
    dirs = sorted(glob.glob(os.path.join(BRONZE, source, "ingest_date=*")))
    if not dirs:
        raise FileNotFoundError(f"No Bronze data for '{source}' in {BRONZE}/{source}. Run the extract stage first.")
    log.info("Using %s", dirs[-1])
    return dirs[-1]


def months_between(start: str, end: str) -> list[str]:
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    out, y, m = [], s.year, s.month
    while (y, m) <= (e.year, e.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def madrid(col: str) -> pl.Expr:
    """Unix seconds (UTC) -> timezone-aware Europe/Madrid datetime."""
    return pl.from_epoch(pl.col(col), time_unit="s").dt.replace_time_zone("UTC").dt.convert_time_zone(TZ)


def period_bounds() -> tuple[datetime, datetime]:
    """START_DATE 00:00 .. END_DATE 24:00, local time."""
    start = pl.select(pl.lit(START_DATE).str.to_datetime("%Y-%m-%d").dt.replace_time_zone(TZ)).item()
    end = pl.select((pl.lit(END_DATE).str.to_datetime("%Y-%m-%d") + pl.duration(days=1)).dt.replace_time_zone(TZ)).item()
    return start, end


def clean_text(value: str | None, upper: bool = False) -> str | None:
    """Repair encoding, remove URLs, collapse whitespace; optionally upper-case."""
    if value is None:
        return None
    if "Ã" in value or "Â" in value:            # UTF-8 bytes read as Latin-1 ("Ã­" instead of "í")
        try:
            value = value.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    value = unicodedata.normalize("NFC", value)
    value = URL_RE.sub("", value)
    value = SPACES_RE.sub(" ", value).strip()
    value = re.sub(r"\bC\s*/\s*", "C/ ", value)  # "C / PROVENÇA" -> "C/ PROVENÇA"
    if upper:
        value = value.upper()
    return value or None


def split_cross_street(value: str | None) -> dict:
    """'02-Eixample/05-el Fort Pienc' -> district 2 'Eixample', neighbourhood 5 'el Fort Pienc'."""
    out = {"district_code": None, "district_name": None, "neighbourhood_code": None, "neighbourhood_name": None}
    if not value or "/" not in value:
        return out
    district, neighbourhood = value.split("/", 1)
    d_code, _, d_name = district.partition("-")
    n_code, _, n_name = neighbourhood.partition("-")
    if d_code.strip().isdigit():
        out["district_code"] = int(d_code)
        out["district_name"] = DISTRICTS.get(int(d_code), clean_text(d_name))
    if n_code.strip().isdigit():
        out["neighbourhood_code"] = int(n_code)
        out["neighbourhood_name"] = clean_text(n_name)
    return out


def write_partitioned(df: pl.DataFrame, table: str, month: str | None = None) -> str:
    """Write into the run's temporary folder; folders are swapped in at the end."""
    folder = os.path.join(SILVER, f".tmp_{table}")
    if month:
        folder = os.path.join(folder, f"month={month}")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "data.parquet")
    df.write_parquet(path, compression="zstd")
    return path


def swap_in(table: str) -> None:
    """Replace silver/<table> with the freshly written version (makes re-runs safe)."""
    final, tmp = os.path.join(SILVER, table), os.path.join(SILVER, f".tmp_{table}")
    if os.path.exists(final):
        shutil.rmtree(final)
    os.rename(tmp, final)


def add_lineage(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_columns(pl.lit(PIPELINE_VERSION).alias("pipeline_version"), pl.lit(RUN_ID).alias("run_id"))


# ---------------------------------------------------------------- bicing status

def transform_status(report: dict) -> None:
    files = sorted(glob.glob(os.path.join(latest_ingest_dir("bicing_status"), "*.csv")))
    if not files:
        raise FileNotFoundError("No bicing_status CSV files in Bronze")
    start, end = period_bounds()

    base = (
        pl.scan_csv(files, null_values=["NA", ""], schema_overrides=STATUS_COLUMNS)
        .select(list(STATUS_COLUMNS))
        .with_columns(reported_ts=madrid("last_reported"), snapshot_ts=madrid("last_updated"))
    )
    # Rows whose reading (last_reported) falls outside the period: mostly stations whose last
    # reading is months old and is repeated in every snapshot (stale, not current data).
    rows_raw, outside = base.select(
        pl.len(), ((pl.col("reported_ts") < start) | (pl.col("reported_ts") >= end)).sum()
    ).collect().row(0)
    stats = {"rows_raw": rows_raw, "outside_period_or_stale_removed": outside,
             "rows_in_period": 0, "invalid_removed": 0, "duplicates_removed": 0, "rows_out": 0,
             "bike_type_sum_mismatch": 0, "by_status": {}}
    log.info("bicing_status: %d raw rows, %d with a reading outside the period (stale) removed", rows_raw, outside)
    snapshot_times = []

    for month in months_between(START_DATE, END_DATE):
        y, m = map(int, month.split("-"))
        month_df = (
            base.filter(
                (pl.col("reported_ts") >= start) & (pl.col("reported_ts") < end)
                & (pl.col("reported_ts").dt.year() == y) & (pl.col("reported_ts").dt.month() == m)
            )
            .collect()
        )
        n_in = month_df.height

        valid = month_df.filter(
            pl.col("station_id").is_not_null() & pl.col("last_reported").is_not_null()
            & pl.col("last_updated").is_not_null() & pl.col("status").is_not_null()
            & (pl.col("num_bikes_available") >= 0) & (pl.col("num_docks_available") >= 0)
            & (pl.col("num_bikes_available_types.mechanical") >= 0)
            & (pl.col("num_bikes_available_types.ebike") >= 0)
        )
        n_valid = valid.height

        # Same station + same last_reported = same reading published in several snapshots:
        # keep the first snapshot that published it.
        dedup = (
            valid.sort(["station_id", "last_updated"])
            .unique(subset=["station_id", "last_reported"], keep="first", maintain_order=True)
        )

        out = add_lineage(
            dedup.select(
                pl.col("station_id").cast(pl.Int32),
                "snapshot_ts",
                "reported_ts",
                pl.col("status").str.strip_chars().str.to_uppercase(),
                pl.col("num_bikes_available").cast(pl.Int16),
                pl.col("num_bikes_available_types.mechanical").cast(pl.Int16).alias("num_mechanical_available"),
                pl.col("num_bikes_available_types.ebike").cast(pl.Int16).alias("num_ebike_available"),
                pl.col("num_docks_available").cast(pl.Int16),
                (pl.col("is_charging_station").str.to_uppercase() == "TRUE").alias("is_charging_station"),
                (pl.col("is_installed") == 1).alias("is_installed"),
                (pl.col("is_renting") == 1).alias("is_renting"),
                (pl.col("is_returning") == 1).alias("is_returning"),
            ).sort(["snapshot_ts", "station_id"])
        )
        write_partitioned(out, "bicing_status", month)
        log.info("bicing_status %s: %d rows in period, %d invalid, %d duplicates removed -> %d rows",
                 month, n_in, n_in - n_valid, n_valid - dedup.height, out.height)

        stats["rows_in_period"] += n_in
        stats["invalid_removed"] += n_in - n_valid
        stats["duplicates_removed"] += n_valid - dedup.height
        stats["rows_out"] += out.height
        stats["bike_type_sum_mismatch"] += out.filter(
            pl.col("num_mechanical_available") + pl.col("num_ebike_available") != pl.col("num_bikes_available")
        ).height
        for status, n in out.group_by("status").len().iter_rows():
            stats["by_status"][status] = stats["by_status"].get(status, 0) + n
        snapshot_times.append(out.select(pl.col("snapshot_ts").unique()))

    swap_in("bicing_status")

    # Missing-data report: gaps between consecutive snapshots (e.g. 29 Sep -> 6 Oct)
    times = pl.concat(snapshot_times).unique().sort("snapshot_ts")
    gaps = (
        times.with_columns(prev=pl.col("snapshot_ts").shift(1))
        .with_columns(minutes=(pl.col("snapshot_ts") - pl.col("prev")).dt.total_minutes())
        .filter(pl.col("minutes") > GAP_THRESHOLD_MINUTES)
    )
    stats["snapshots"] = times.height
    stats["gaps"] = [
        {"from": str(r["prev"]), "to": str(r["snapshot_ts"]), "hours": round(r["minutes"] / 60, 1)}
        for r in gaps.iter_rows(named=True)
    ]
    for g in stats["gaps"]:
        log.warning("Data gap: no snapshots from %s to %s (%.1f h)", g["from"], g["to"], g["hours"])
    report["bicing_status"] = stats


# ---------------------------------------------------------------- bicing station information

def transform_stations(report: dict) -> None:
    files = sorted(glob.glob(os.path.join(latest_ingest_dir("bicing_information"), "*.csv")))
    if not files:
        raise FileNotFoundError("No bicing_information CSV files in Bronze")

    # The station attributes are repeated in every 5-minute snapshot (8.5 M rows for ~550 stations).
    # Keep only the rows where a station's attributes change, file by file, so memory stays small.
    rows_in, changes = 0, []
    for f in files:
        lf = (
            pl.scan_csv(f, null_values=["NA", ""], infer_schema=False)
            .select(["station_id", "last_updated", *STATION_ATTRIBUTES])
            .with_columns(
                pl.col("station_id").cast(pl.Int64), pl.col("last_updated").cast(pl.Int64),
                attr_key=pl.concat_str([pl.col(c).fill_null("") for c in STATION_ATTRIBUTES], separator="|"),
            )
            .filter(pl.col("station_id").is_not_null() & pl.col("last_updated").is_not_null())
        )
        rows_in += lf.select(pl.len()).collect().item()
        changes.append(
            lf.sort(["station_id", "last_updated"])
            .filter(pl.col("attr_key") != pl.col("attr_key").shift(1).over("station_id").fill_null(""))
            .unique(subset=["station_id", "last_updated"], keep="first", maintain_order=True)
            .collect()
        )

    # Re-check across files: October's first row repeats September's last version
    versions = (
        pl.concat(changes).sort(["station_id", "last_updated"])
        .filter(pl.col("attr_key") != pl.col("attr_key").shift(1).over("station_id").fill_null(""))
        .with_columns(valid_from=madrid("last_updated"))
        .with_columns(
            valid_to=pl.col("valid_from").shift(-1).over("station_id"),
            version=pl.col("valid_from").rank("ordinal").over("station_id").cast(pl.Int16),
        )
    )

    # Text normalisation on the (small) version table
    records = []
    for r in versions.iter_rows(named=True):
        rec = {
            "station_id": r["station_id"],
            "version": r["version"],
            "valid_from": r["valid_from"],
            "valid_to": r["valid_to"],
            "is_current": r["valid_to"] is None,
            "name": clean_text(r["name"], upper=True),
            "address": clean_text(r["address"], upper=True),
            "physical_configuration": clean_text(r["physical_configuration"], upper=True),
            "post_code": clean_text(r["post_code"]),
            "lat": float(r["lat"]) if r["lat"] else None,
            "lon": float(r["lon"]) if r["lon"] else None,
            "altitude": float(r["altitude"]) if r["altitude"] else None,
            "capacity": int(float(r["capacity"])) if r["capacity"] else None,
            "nearby_distance": float(r["nearby_distance"]) if r["nearby_distance"] else None,
            "is_charging_station": (r["is_charging_station"] or "").upper() == "TRUE",
        }
        rec.update(split_cross_street(clean_text(r["cross_street"])))
        records.append(rec)

    stations = add_lineage(pl.DataFrame(records, infer_schema_length=None).with_columns(
        pl.col("station_id").cast(pl.Int32),
        pl.col("version").cast(pl.Int16),
        pl.col("valid_from").dt.convert_time_zone(TZ),
        pl.col("valid_to").dt.convert_time_zone(TZ),
        pl.col("capacity").cast(pl.Int16),
        pl.col("district_code").cast(pl.Int8),
        pl.col("neighbourhood_code").cast(pl.Int16),
    ))
    invalid = stations.filter(
        pl.col("lat").is_null() | pl.col("lon").is_null() | pl.col("capacity").is_null() | (pl.col("capacity") <= 0)
    ).height
    write_partitioned(stations, "bicing_station")
    swap_in("bicing_station")

    multi = stations.group_by("station_id").len().filter(pl.col("len") > 1).height
    log.info("bicing_station: %d rows in -> %d versions of %d stations (%d stations changed attributes)",
             rows_in, stations.height, stations["station_id"].n_unique(), multi)
    report["bicing_station"] = {
        "rows_in": rows_in, "versions_out": stations.height,
        "stations": stations["station_id"].n_unique(), "stations_with_changes": multi,
        "versions_missing_location_or_capacity": invalid,
        "dropped_columns": {"rental_uris": "always empty (NA)", "external_id/short_name/x_ride_code_support/ttl": "not used"},
    }


# ---------------------------------------------------------------- weather

def transform_weather(report: dict) -> None:
    files = sorted(glob.glob(os.path.join(latest_ingest_dir("weather"), "*.json")))
    if not files:
        raise FileNotFoundError("No weather JSON in Bronze")
    with open(files[-1], encoding="utf-8") as f:
        payload = json.load(f)

    hourly = payload["hourly"]
    lengths = {k: len(v) for k, v in hourly.items()}
    if len(set(lengths.values())) != 1:
        raise ValueError(f"Weather lists have different lengths: {lengths}")

    start, end = period_bounds()
    df = (
        pl.DataFrame(hourly)
        # Open-Meteo returns local Europe/Madrid times without an offset. On the night the clocks
        # go back (25 Oct, 02:00 happens twice) it lists the hour once: we take the first one.
        .with_columns(
            pl.col("time").str.to_datetime("%Y-%m-%dT%H:%M")
            .dt.replace_time_zone(TZ, ambiguous="earliest", non_existent="null").alias("hour_ts")
        )
        .drop("time")
    )
    n_in = df.height
    df = df.filter(pl.col("hour_ts").is_not_null() & (pl.col("hour_ts") >= start) & (pl.col("hour_ts") < end))
    df = df.unique(subset=["hour_ts"], keep="first").sort("hour_ts")
    df = add_lineage(df.select(
        "hour_ts",
        pl.col("temperature_2m").cast(pl.Float32).alias("temperature_c"),
        pl.col("precipitation").cast(pl.Float32).alias("precipitation_mm"),
        pl.col("rain").cast(pl.Float32).alias("rain_mm"),
        pl.col("wind_speed_10m").cast(pl.Float32).alias("wind_speed_kmh"),
        pl.col("relative_humidity_2m").cast(pl.Int16).alias("relative_humidity_pct"),
        pl.col("cloud_cover").cast(pl.Int16).alias("cloud_cover_pct"),
        pl.col("weather_code").cast(pl.Int16),
    ))
    for month in months_between(START_DATE, END_DATE):
        y, m = map(int, month.split("-"))
        part = df.filter((pl.col("hour_ts").dt.year() == y) & (pl.col("hour_ts").dt.month() == m))
        write_partitioned(part, "weather_hourly", month)
    swap_in("weather_hourly")

    nulls = {c: n for c, n in zip(df.columns, df.null_count().row(0)) if n}
    log.info("weather_hourly: %d hours in -> %d hours out, nulls: %s", n_in, df.height, nulls or "none")
    report["weather_hourly"] = {"rows_in": n_in, "rows_out": df.height, "null_values": nulls,
                                "units": payload.get("hourly_units", {})}


# ---------------------------------------------------------------- main

def main() -> int:
    log.info("Run %s, period %s .. %s, version %s", RUN_ID, START_DATE, END_DATE, PIPELINE_VERSION)
    os.makedirs(SILVER, exist_ok=True)
    for leftover in glob.glob(os.path.join(SILVER, ".tmp_*")):   # from a crashed earlier run
        shutil.rmtree(leftover)

    report = {"run_id": RUN_ID, "pipeline_version": PIPELINE_VERSION, "start_date": START_DATE,
              "end_date": END_DATE, "created_at": datetime.now(timezone.utc).isoformat()}
    try:
        transform_weather(report)
        transform_stations(report)
        transform_status(report)
    except Exception:
        log.exception("transform-silver failed")
        return 1

    os.makedirs(os.path.join(SILVER, "_quality"), exist_ok=True)
    with open(os.path.join(SILVER, "_quality", "silver_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    log.info("Done. Quality report: %s", os.path.join(SILVER, "_quality", "silver_report.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
