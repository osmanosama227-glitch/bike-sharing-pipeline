-- Phase 3, Step 2: load staging.clean_bike_hourly into the core star schema.
-- Run via:  python -m scripts.load_core        (NOT by hand in psql, so the
-- row-count check in load_core.py runs and the transaction is verified)
-- Idempotent: dimensions use ON CONFLICT, fact_rentals is TRUNCATE + INSERT
-- inside this single transaction, so a re-run on the same cleaned data
-- produces exactly the same rows. That is the Phase 4 idempotency proof.
-- Source of truth for the values is staging.clean_bike_hourly; the raw
-- table staging.stg_bike_hourly is never read here.

BEGIN;

-- --- core.dim_date: one row per distinct date in the cleaned data -------
-- Season names follow the UCI code (1 Spring, 2 Summer, 3 Fall, 4 Winter),
-- NOT the astronomical season: UCI season 1 runs 21 Dec–20 Mar, so
-- relabelling it "Winter" would contradict the source dictionary.
-- is_holiday / is_working_day are per-date aggregates (MAX) because the
-- source stores them per hour and they are constant within a date.
INSERT INTO core.dim_date (
    date_key, calendar_year, calendar_month, month_name, weekday,
    weekday_name, season_code, season_name, is_holiday, is_working_day, is_weekend
)
SELECT
    dteday,
    EXTRACT(YEAR FROM dteday)::SMALLINT,
    EXTRACT(MONTH FROM dteday)::SMALLINT,
    TO_CHAR(dteday, 'Month'),
    weekday,
    CASE weekday
        WHEN 0 THEN 'Sunday' WHEN 1 THEN 'Monday' WHEN 2 THEN 'Tuesday'
        WHEN 3 THEN 'Wednesday' WHEN 4 THEN 'Thursday' WHEN 5 THEN 'Friday'
        WHEN 6 THEN 'Saturday' END,
    season,
    CASE season
        WHEN 1 THEN 'Spring' WHEN 2 THEN 'Summer'
        WHEN 3 THEN 'Fall' WHEN 4 THEN 'Winter' END,
    BOOL_OR(holiday),
    BOOL_OR(workingday),
    weekday IN (0, 6)
FROM staging.clean_bike_hourly
GROUP BY dteday, weekday, season
ON CONFLICT (date_key) DO UPDATE SET
    calendar_year = EXCLUDED.calendar_year,
    calendar_month = EXCLUDED.calendar_month,
    month_name = EXCLUDED.month_name,
    weekday = EXCLUDED.weekday,
    weekday_name = EXCLUDED.weekday_name,
    season_code = EXCLUDED.season_code,
    season_name = EXCLUDED.season_name,
    is_holiday = EXCLUDED.is_holiday,
    is_working_day = EXCLUDED.is_working_day,
    is_weekend = EXCLUDED.is_weekend;

-- --- core.fact_rentals: one row per recorded hour ------------------------
-- TRUNCATE + INSERT (not INSERT ... ON CONFLICT) because the whole fact
-- table is a full refresh of a fixed historical dataset: it is simpler
-- to reason about, and a re-run can never leave stale rows behind.
TRUNCATE core.fact_rentals;

INSERT INTO core.fact_rentals (
    rental_id, date_key, hour_of_day, weather_key,
    temperature_c, feels_like_c, humidity_pct, wind_speed,
    casual, registered, total_rentals
)
SELECT
    c.instant,
    c.dteday,
    c.hr,
    c.weathersit,
    c.temp_c,
    c.feels_like_c,
    c.humidity_pct,
    c.wind_speed,
    c.casual,
    c.registered,
    c.cnt
FROM staging.clean_bike_hourly c
JOIN core.dim_date d ON d.date_key = c.dteday
JOIN core.dim_weather w ON w.weather_key = c.weathersit;

COMMIT;
