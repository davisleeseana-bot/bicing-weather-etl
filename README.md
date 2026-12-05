# Bicing Availability & Weather ETL Pipeline

Containerised ETL pipeline that combines **Bicing station status** (Open Data BCN, every 5 minutes)
with **hourly weather** (Open-Meteo) to show when and where Barcelona's Bicing stations run empty
or full, so BSM can plan bike rebalancing proactively.

*MIA – Infrastructure, Project 1*

## Architecture

```
 EXTRACT                 TRANSFORM                      LOAD          SERVE
 extract-bicing  ─┐
                  ├─> transform-silver ─> transform-gold ─> load ─> PostgreSQL ─> dashboard (FastAPI + JS)
 extract-weather ─┘        (Silver)          (Gold)              (TimescaleDB)
     (Bronze)

 orchestrator (Apache Airflow) runs the stages in order: DAG "bicing_weather_etl"
```

Each stage runs in its own Docker container. All stages share the `data/` folder (the data lake),
organised in medallion layers:

| Layer | Content | Rule |
|---|---|---|
| `data/bronze/` | Raw files exactly as downloaded (`.7z`, CSV, JSON), by `ingest_date` | Never modified |
| `data/silver/` | Clean, deduplicated, typed data (Parquet) | Schema enforced |
| `data/gold/` | Business tables (station × hour + weather) | Ready for the dashboard |

## Repository layout

```
airflow/dags/          Airflow DAG (bicing_etl.py)
services/<stage>/      One folder per container (Dockerfile + code)
db/migrations/         Numbered SQL migration scripts
data/                  Data lake (not in Git; created by the pipeline)
docs/                  Documentation (CONTRIBUTING.md = versioning rules)
docker-compose.yml     Defines every container
.env.example           Settings template
```

## How to run

**Requirements:** Docker Desktop (with Docker Compose) and Git.

```bash
# 1. Get the code
git clone git@github.com:davisleeseana-bot/bicing-weather-etl.git
cd bicing-weather-etl

# 2. Create your settings file (edit the password if you like)
cp .env.example .env

# 3. Build the pipeline images
docker compose --profile pipeline build

# 4. Start Airflow, PostgreSQL and the Docker proxy
docker compose up -d orchestrator
```

Open **http://localhost:8080** (user `admin`, password `admin`). The DAG `bicing_weather_etl`
runs once automatically; press ▶ to run it again.

### Run a single stage by hand

```bash
docker compose run --rm extract-weather
docker compose run --rm extract-bicing
```

### Other services

| Service | URL |
|---|---|
| Airflow | http://localhost:8080 |
| Dashboard (`docker compose up -d dashboard`) | http://localhost:8000 (API docs: /docs) |
| PostgreSQL | `localhost:5432` (credentials in `.env`) |

### Stop everything

```bash
docker compose down          # stop containers (data in data/ and the database are kept)
docker compose down -v       # also delete the database volume
```

## Data sources

| Source | Access | Period |
|---|---|---|
| Bicing station status & information | Open Data BCN CKAN API (`estat-estacions-bicing`, `informacio-estacions-bicing`), monthly `.7z` | Sep–Oct 2026 |
| Weather (temperature, rain, wind, humidity, cloud cover, weather code) | Open-Meteo archive API, no key | Sep–Oct 2026, hourly |

Change the period in `.env` (`START_DATE`, `END_DATE`).

## Notes

- Airflow uses SQLite and the SequentialExecutor: fine for a single-machine course project;
  production would use PostgreSQL and the LocalExecutor/CeleryExecutor.
- Versioning rules (branches, tags, image versions, data and schema versions): see
  [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md).
