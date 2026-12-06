-- 004: views answering the dashboard's five questions (Problem definition 1.3).
-- Shares are weighted by the number of snapshots, so hours with more data count more.
-- The 29 Sep -> 6 Oct gap has no rows, so it never enters an average.

-- 1. Where? / 4. Bike type: one row per station (current attributes), whole period
CREATE OR REPLACE VIEW v_station_availability AS
SELECT s.station_id, s.name, s.address, s.district_name, s.neighbourhood_name,
       s.lat, s.lon, s.capacity,
       SUM(f.pct_time_empty * f.n_snapshots)         / SUM(f.n_snapshots) AS pct_time_empty,
       SUM(f.pct_time_full * f.n_snapshots)          / SUM(f.n_snapshots) AS pct_time_full,
       SUM(f.pct_time_no_ebike * f.n_snapshots)      / SUM(f.n_snapshots) AS pct_time_no_ebike,
       SUM(f.pct_time_no_mechanical * f.n_snapshots) / SUM(f.n_snapshots) AS pct_time_no_mechanical,
       AVG(f.activity)                                                    AS avg_activity_per_hour,
       SUM(f.n_snapshots)                                                 AS n_snapshots
FROM fact_station_hour f
JOIN dim_station s ON s.station_id = f.station_id AND s.is_current
GROUP BY s.station_id, s.name, s.address, s.district_name, s.neighbourhood_name, s.lat, s.lon, s.capacity;

-- Same per district
CREATE OR REPLACE VIEW v_district_availability AS
SELECT district_name,
       COUNT(*)                                                  AS stations,
       SUM(pct_time_empty * n_snapshots) / SUM(n_snapshots)      AS pct_time_empty,
       SUM(pct_time_full * n_snapshots) / SUM(n_snapshots)       AS pct_time_full,
       SUM(pct_time_no_ebike * n_snapshots) / SUM(n_snapshots)   AS pct_time_no_ebike
FROM v_station_availability
GROUP BY district_name;

-- 2. When? hour x weekday heatmap, whole city
CREATE OR REPLACE VIEW v_heatmap_hour_weekday AS
SELECT weekday, hour_of_day,
       SUM(pct_time_empty * n_snapshots)    / SUM(n_snapshots) AS pct_time_empty,
       SUM(pct_time_full * n_snapshots)     / SUM(n_snapshots) AS pct_time_full,
       SUM(pct_time_no_ebike * n_snapshots) / SUM(n_snapshots) AS pct_time_no_ebike,
       AVG(activity)                                           AS avg_activity_per_station_hour,
       COUNT(DISTINCT date)                                    AS days_with_data
FROM fact_station_hour
GROUP BY weekday, hour_of_day;

-- 3. Weather: failure rates and activity by rain, temperature and wind band
CREATE OR REPLACE VIEW v_weather_impact AS
SELECT 'rain' AS factor, rain_band AS band,
       SUM(pct_time_empty * n_snapshots) / SUM(n_snapshots) AS pct_time_empty,
       SUM(pct_time_full * n_snapshots)  / SUM(n_snapshots) AS pct_time_full,
       AVG(activity) AS avg_activity_per_station_hour,
       COUNT(DISTINCT hour_ts) AS hours
FROM fact_station_hour GROUP BY rain_band
UNION ALL
SELECT 'temperature', temperature_band,
       SUM(pct_time_empty * n_snapshots) / SUM(n_snapshots),
       SUM(pct_time_full * n_snapshots)  / SUM(n_snapshots),
       AVG(activity), COUNT(DISTINCT hour_ts)
FROM fact_station_hour GROUP BY temperature_band
UNION ALL
SELECT 'wind', wind_band,
       SUM(pct_time_empty * n_snapshots) / SUM(n_snapshots),
       SUM(pct_time_full * n_snapshots)  / SUM(n_snapshots),
       AVG(activity), COUNT(DISTINCT hour_ts)
FROM fact_station_hour GROUP BY wind_band;

-- 5. Priorities: each station's risk for a time slot and weather condition.
-- The dashboard filters on hour_of_day / is_weekend / is_rainy and takes the top 20 by risk:
--   SELECT * FROM v_station_slot_risk
--   WHERE hour_of_day = 8 AND NOT is_weekend AND NOT is_rainy
--   ORDER BY pct_time_empty_or_full DESC LIMIT 20;
CREATE OR REPLACE VIEW v_station_slot_risk AS
SELECT f.station_id, s.name, s.district_name, s.lat, s.lon,
       f.hour_of_day, f.is_weekend, f.is_rainy,
       SUM(f.pct_time_empty * f.n_snapshots) / SUM(f.n_snapshots)                       AS pct_time_empty,
       SUM(f.pct_time_full * f.n_snapshots)  / SUM(f.n_snapshots)                       AS pct_time_full,
       SUM((f.pct_time_empty + f.pct_time_full) * f.n_snapshots) / SUM(f.n_snapshots)   AS pct_time_empty_or_full,
       COUNT(*)                                                                         AS hours_observed
FROM fact_station_hour f
JOIN dim_station s ON s.station_id = f.station_id AND s.is_current
GROUP BY f.station_id, s.name, s.district_name, s.lat, s.lon, f.hour_of_day, f.is_weekend, f.is_rainy;
