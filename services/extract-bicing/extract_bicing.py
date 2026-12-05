"""
extract-bicing
--------------
Downloads the monthly Bicing files (station status + station information)
from Open Data BCN through its CKAN API, unpacks the .7z archives and stores
everything unchanged in the Bronze layer.

Settings (environment variables):
  START_DATE / END_DATE   period to download (YYYY-MM-DD); every month in between is fetched
  DATA_DIR                root of the data lake inside the container (default /data)
"""
import logging
import os
import re
import sys
import time
from datetime import date, datetime

import py7zr
import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [extract-bicing] %(levelname)s %(message)s")
log = logging.getLogger(__name__)

CKAN_API = "https://opendata-ajuntament.barcelona.cat/data/api/3/action/package_show"
DATASETS = {
    "bicing_status": "estat-estacions-bicing",            # bikes/docks every 5 minutes
    "bicing_information": "informacio-estacions-bicing",  # name, location, capacity...
}

START_DATE = os.getenv("START_DATE", "2026-09-01")
END_DATE = os.getenv("END_DATE", "2026-10-31")
DATA_DIR = os.getenv("DATA_DIR", "/data")

MAX_RETRIES = 6
TIMEOUT_SECONDS = 60
RETRY_STATUS = {429, 500, 502, 503, 504}   # "busy / temporary error" answers worth retrying


def get_with_retries(url: str, **kwargs) -> requests.Response:
    """GET a URL; on HTTP 503 (and other temporary errors) wait 1, 2, 4, 8... seconds and retry."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(url, timeout=TIMEOUT_SECONDS, **kwargs)
            if response.status_code in RETRY_STATUS:
                raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
            response.raise_for_status()
            return response
        except requests.RequestException as error:
            if attempt == MAX_RETRIES:
                raise
            wait = 2 ** (attempt - 1)
            log.warning("Attempt %d/%d failed for %s (%s). Retrying in %d s",
                        attempt, MAX_RETRIES, url, error, wait)
            time.sleep(wait)


def months_between(start: str, end: str) -> list[str]:
    """['2026_09', '2026_10'] for 2026-09-01 .. 2026-10-31"""
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    months, y, m = [], s.year, s.month
    while (y, m) <= (e.year, e.month):
        months.append(f"{y}_{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


def list_resources(dataset_id: str) -> list[dict]:
    """Ask CKAN which files the dataset has."""
    response = get_with_retries(CKAN_API, params={"id": dataset_id})
    body = response.json()
    if not body.get("success"):
        raise RuntimeError(f"CKAN returned success=false for {dataset_id}")
    return body["result"]["resources"]


def file_name_for(resource: dict) -> str:
    """Build a readable file name from the CKAN resource name.
    (The download URLs all end in '/download', so they can't be used as file names.)"""
    name = resource.get("name") or resource.get("id")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    # The portal's "format" can be a MIME type like "application/x-7z-compressed",
    # so only add an extension when the name has none.
    if not os.path.splitext(name)[1]:
        fmt = (resource.get("format") or "").lower()
        name += ".7z" if "7z" in fmt else ".bin"
    return name


def download_and_extract(resource: dict, out_dir: str) -> None:
    url = resource["url"]
    os.makedirs(out_dir, exist_ok=True)
    archive_path = os.path.join(out_dir, file_name_for(resource))
    if os.path.exists(archive_path):
        log.info("Already downloaded, skipping: %s", archive_path)   # idempotent: safe to re-run
        return
    log.info("Downloading %s  (%s)", resource.get("name"), url)
    response = get_with_retries(url, stream=True)
    tmp_path = archive_path + ".part"
    with open(tmp_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            f.write(chunk)
    os.rename(tmp_path, archive_path)   # only a complete download gets the final name
    log.info("Saved %s (%.1f MB)", os.path.basename(archive_path), os.path.getsize(archive_path) / 1e6)

    if py7zr.is_7zfile(archive_path):   # check the file's content, not its name
        with py7zr.SevenZipFile(archive_path, mode="r") as archive:
            names = archive.getnames()
            archive.extractall(path=out_dir)
        log.info("Extracted %s into %s", names, out_dir)


def main() -> int:
    months = months_between(START_DATE, END_DATE)
    ingest_date = datetime.now().strftime("%Y-%m-%d")
    log.info("Months to fetch: %s", months)

    for source, dataset_id in DATASETS.items():
        resources = list_resources(dataset_id)
        out_dir = os.path.join(DATA_DIR, "bronze", source, f"ingest_date={ingest_date}")
        for month in months:
            matches = [r for r in resources
                       if month in (r.get("name", "") + r.get("url", ""))]
            if not matches:
                log.error("No file for %s in %s. Available files:", month, dataset_id)
                for r in resources[-12:]:
                    log.error("   %s  ->  %s", r.get("name"), r.get("url"))
                raise RuntimeError(f"Missing {source} for {month}")
            for r in matches:
                download_and_extract(r, out_dir)

    log.info("extract-bicing finished")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        log.error("extract-bicing failed: %s", error)
        sys.exit(1)
