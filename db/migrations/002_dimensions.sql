-- 002: dimension tables.

-- One row per station version (slowly changing dimension, type 2).
-- station_version_key = station_id * 1000 + version
CREATE TABLE IF NOT EXISTS dim_station (
    station_version_key     bigint      PRIMARY KEY,
    station_id              integer     NOT NULL,
    version                 smallint    NOT NULL,
    valid_from              timestamptz NOT NULL,
    valid_to                timestamptz,                 -- NULL = current version
    is_current              boolean     NOT NULL,
    name                    text,
    address                 text,
    physical_configuration  text,
    post_code               text,
    lat                     double precision,
    lon                     double precision,
    altitude                double precision,
    capacity                smallint,
    nearby_distance         double precision,
    is_charging_station     boolean,
    district_code           smallint,
    district_name           text,
    neighbourhood_code      smallint,
    neighbourhood_name      text,
    pipeline_version        text        NOT NULL,
    run_id                  text        NOT NULL,
    UNIQUE (station_id, version)
);
CREATE INDEX IF NOT EXISTS ix_dim_station_current ON dim_station (station_id) WHERE is_current;

-- Hourly weather for Barcelona (Open-Meteo), with the bands used by the dashboard
CREATE TABLE IF NOT EXISTS dim_weather_hour (
    hour_ts                 timestamptz PRIMARY KEY,
    temperature_c           real,
    precipitation_mm        real,
    rain_mm                 real,
    wind_speed_kmh          real,
    relative_humidity_pct   smallint,
    cloud_cover_pct         smallint,
    weather_code            smallint,
    is_rainy                boolean,
    rain_band               text,
    temperature_band        text,
    wind_band               text,
    pipeline_version        text        NOT NULL,
    run_id                  text        NOT NULL
);
