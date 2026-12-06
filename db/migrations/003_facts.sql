-- 003: fact tables. fact_station_hour is a TimescaleDB hypertable partitioned by hour_ts.
-- Metric definitions: see services/transform-gold/transform_gold.py (Problem definition 1.4).

CREATE TABLE IF NOT EXISTS fact_station_hour (
    station_id              integer     NOT NULL,
    hour_ts                 timestamptz NOT NULL,
    station_version_key     bigint      REFERENCES dim_station (station_version_key),
    n_snapshots             smallint    NOT NULL,       -- IN_SERVICE 5-minute snapshots in the hour
    pct_time_empty          double precision,
    pct_time_full           double precision,
    pct_time_no_ebike       double precision,
    pct_time_no_mechanical  double precision,
    avg_bikes               double precision,
    avg_ebikes              double precision,
    avg_mechanical          double precision,
    avg_docks               double precision,
    min_bikes               smallint,
    max_bikes               smallint,
    activity                integer,                    -- usage proxy, not a trip count
    avg_occupancy_rate      double precision,           -- bikes / capacity
    avg_fill_rate           double precision,           -- bikes / (bikes + free docks)
    capacity                smallint,
    temperature_c           real,
    precipitation_mm        real,
    rain_mm                 real,
    wind_speed_kmh          real,
    relative_humidity_pct   smallint,
    weather_code            smallint,
    is_rainy                boolean,
    rain_band               text,
    temperature_band        text,
    wind_band               text,
    date                    date        NOT NULL,
    hour_of_day             smallint    NOT NULL,
    weekday                 smallint    NOT NULL,       -- 1 = Monday ... 7 = Sunday
    is_weekend              boolean     NOT NULL,
    pipeline_version        text        NOT NULL,
    run_id                  text        NOT NULL,
    PRIMARY KEY (station_id, hour_ts)
);
SELECT create_hypertable('fact_station_hour', 'hour_ts', chunk_time_interval => INTERVAL '7 days',
                         if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS ix_fact_hour_slot ON fact_station_hour (hour_of_day, weekday);
CREATE INDEX IF NOT EXISTS ix_fact_hour_weather ON fact_station_hour (is_rainy, temperature_band, wind_band);

CREATE TABLE IF NOT EXISTS fact_station_day (
    station_id              integer     NOT NULL,
    date                    date        NOT NULL,
    n_snapshots             integer     NOT NULL,
    hours_with_data         smallint    NOT NULL,
    pct_time_empty          double precision,
    pct_time_full           double precision,
    pct_time_no_ebike       double precision,
    pct_time_no_mechanical  double precision,
    avg_occupancy_rate      double precision,
    avg_fill_rate           double precision,
    activity                integer,
    temperature_mean_c      real,
    temperature_max_c       real,
    precipitation_total_mm  real,
    rainy_hours             smallint,
    wind_max_kmh            real,
    weekday                 smallint    NOT NULL,
    is_weekend              boolean     NOT NULL,
    pipeline_version        text        NOT NULL,
    run_id                  text        NOT NULL,
    PRIMARY KEY (station_id, date)
);
