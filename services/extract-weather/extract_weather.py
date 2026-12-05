"""
extract-weather
---------------
Downloads hourly weather for Barcelona from the Open-Meteo archive API
and stores the raw JSON, unchanged, in the Bronze layer.

Settings (environment variables):
  START_DATE   first day to download (YYYY-MM-DD)
  END_DATE     last day to download (YYYY-MM-DD)
  DATA_DIR     root of the data lake inside the container (default /data)
"""
import json
import logging
import os
import sys
import time
from datetime import date, datetime

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [extract-weather] %(levelname)s %(message)s")
log = logging.getLogger(__name__)

API_URL = "https://archive-api.open-meteo.com/v1/archive"
LATITUDE = 41.3874     # Barcelona city centre
LONGITUDE = 2.1686
HOURLY_VARIABLES = [
    "temperature_2m",
    "precipitation",
    "rain",
    "wind_speed_10m",
    "relative_humidity_2m",
    "cloud_cover",
    "weather_code",
]

START_DATE = os.getenv("START_DATE", "2026-09-01")
END_DATE = os.getenv("END_DATE", "2026-10-31")
DATA_DIR = os.getenv("DATA_DIR", "/data")

MAX_RETRIES = 5        # how many times to try before giving up
TIMEOUT_SECONDS = 30   # max wait for one answer from the API


def fetch_with_retries(params: dict) -> dict:
    """Call the API; on failure wait 1s, 2s, 4s, 8s... (exponential backoff) and retry."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            log.info("Calling Open-Meteo (attempt %d/%d)", attempt, MAX_RETRIES)
            response = requests.get(API_URL, params=params, timeout=TIMEOUT_SECONDS)
            response.raise_for_status()          # raises an error for 4xx/5xx answers
            return response.json()               # raises an error if the body is not JSON
        except (requests.RequestException, ValueError) as error:
            if attempt == MAX_RETRIES:
                raise
            wait = 2 ** (attempt - 1)
            log.warning("Request failed (%s). Retrying in %d s", error, wait)
            time.sleep(wait)


def validate(payload: dict) -> int:
    """Check the JSON has the fields we need and that every variable has one value per hour."""
    if "hourly" not in payload or "time" not in payload["hourly"]:
        raise ValueError("Response has no 'hourly.time' field")
    hours = payload["hourly"]["time"]
    for variable in HOURLY_VARIABLES:
        values = payload["hourly"].get(variable)
        if values is None:
            raise ValueError(f"Missing variable: {variable}")
        if len(values) != len(hours):
            raise ValueError(f"{variable} has {len(values)} values but there are {len(hours)} hours")
    days = (date.fromisoformat(END_DATE) - date.fromisoformat(START_DATE)).days + 1
    if len(hours) != days * 24:
        raise ValueError(f"Expected {days * 24} hourly rows, got {len(hours)}")
    return len(hours)


def main() -> int:
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "start_date": START_DATE,
        "end_date": END_DATE,
        "hourly": ",".join(HOURLY_VARIABLES),
        "timezone": "Europe/Madrid",
    }
    payload = fetch_with_retries(params)
    rows = validate(payload)

    # Bronze: raw data, partitioned by the day we downloaded it
    ingest_date = datetime.now().strftime("%Y-%m-%d")
    out_dir = os.path.join(DATA_DIR, "bronze", "weather", f"ingest_date={ingest_date}")
    os.makedirs(out_dir, exist_ok=True)
    out_file = os.path.join(out_dir, f"open_meteo_{START_DATE}_{END_DATE}.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    log.info("Saved %d hourly rows to %s", rows, out_file)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        log.error("extract-weather failed: %s", error)
        sys.exit(1)
