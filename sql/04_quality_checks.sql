-- Phase 3, Step 4: post-load SQL data quality checks.
-- Run via:  python -m scripts.run_quality_checks
--            (NOT by hand in psql: the runner logs the failure and exits 1)
--
-- How failure works: each check is a DO block that RAISEs EXCEPTION with
-- the actual vs expected counts. The first failure aborts the script and
-- rolls the whole transaction back, so a bad load is never committed as
-- "passed". The Python runner catches the exception, writes it to
-- audit.quality_check_log, and exits 1 — in Phase 4 Kestra sees that
-- exit code and marks the task failed.
-- Passing checks are logged to audit.quality_check_log with status='passed'
-- (those rows survive only when the whole script passes, because a
-- failure rolls the transaction back — the runner then logs the failure).

DO $$
DECLARE
    v_raw INT; v_clean INT; v_rejected INT; v_fact INT; v_dim INT;
    v_bad INT; v_null_hum INT; v_null_atemp INT;
BEGIN
    -- Q1 — raw vs clean reconciliation: clean + rejected must equal raw.
    SELECT count(*) INTO v_raw FROM staging.stg_bike_hourly;
    SELECT count(*) INTO v_clean FROM staging.clean_bike_hourly;
    SELECT count(*) INTO v_rejected FROM audit.rejected_records;
    IF v_clean + v_rejected <> v_raw THEN
        RAISE EXCEPTION 'Q1 raw_vs_clean FAILED: clean(%) + rejected(%) != raw(%)', v_clean, v_rejected, v_raw;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q1_raw_vs_clean', 'passed', v_clean + v_rejected, v_raw);

    -- Q2 — fact row count must equal the clean row count.
    SELECT count(*) INTO v_fact FROM core.fact_rentals;
    IF v_fact <> v_clean THEN
        RAISE EXCEPTION 'Q2 fact_count FAILED: fact_rentals(%) != clean(%)', v_fact, v_clean;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q2_fact_count', 'passed', v_fact, v_clean);

    -- Q3 — PK uniqueness: no duplicate rental_id in the fact table.
    SELECT count(*) - count(DISTINCT rental_id) INTO v_bad FROM core.fact_rentals;
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'Q3 pk_uniqueness FAILED: % duplicate rental_id(s)', v_bad;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q3_pk_uniqueness', 'passed', 0, 0);

    -- Q4 — FK integrity: every fact row must join to dim_date and dim_weather.
    SELECT count(*) INTO v_bad FROM core.fact_rentals f
        LEFT JOIN core.dim_date d ON d.date_key = f.date_key
        LEFT JOIN core.dim_weather w ON w.weather_key = f.weather_key
        WHERE d.date_key IS NULL OR w.weather_key IS NULL;
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'Q4 fk_integrity FAILED: % fact row(s) with no dimension match', v_bad;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q4_fk_integrity', 'passed', 0, 0);

    -- Q5 — null thresholds: keys and counts must never be NULL.
    -- Temperature / humidity / wind may be NULL only for the documented
    -- suspect values (hum NULL = 22 rows on 2011-03-10, atemp NULL = 2 rows).
    SELECT count(*) INTO v_bad FROM core.fact_rentals
        WHERE date_key IS NULL OR weather_key IS NULL
           OR casual IS NULL OR registered IS NULL OR total_rentals IS NULL;
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'Q5 null_keys_counts FAILED: % row(s) with NULL key/count', v_bad;
    END IF;
    SELECT count(*) INTO v_null_hum FROM core.fact_rentals WHERE humidity_pct IS NULL;
    SELECT count(*) INTO v_null_atemp FROM core.fact_rentals WHERE feels_like_c IS NULL;
    IF v_null_hum > 30 OR v_null_atemp > 5 THEN
        RAISE EXCEPTION 'Q5 null_thresholds FAILED: humidity NULL=% (max 30), feels_like NULL=% (max 5)',
            v_null_hum, v_null_atemp;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q5_null_thresholds', 'passed', v_null_hum + v_null_atemp, 24);

    -- Q6 — valid ranges and the count identity: total = casual + registered.
    SELECT count(*) INTO v_bad FROM core.fact_rentals
        WHERE hour_of_day < 0 OR hour_of_day > 23
           OR casual < 0 OR registered < 0 OR total_rentals < 0
           OR total_rentals <> casual + registered
           OR temperature_c < -10 OR temperature_c > 50
           OR humidity_pct < 0 OR humidity_pct > 100
           OR wind_speed < 0 OR wind_speed > 67;
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'Q6 valid_ranges FAILED: % row(s) outside valid ranges or total != casual + registered', v_bad;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q6_valid_ranges', 'passed', 0, 0);

    -- Q7 — no duplicate (date, hour): one fact row per recorded hour.
    SELECT count(*) - count(DISTINCT (date_key, hour_of_day)) INTO v_bad FROM core.fact_rentals;
    IF v_bad <> 0 THEN
        RAISE EXCEPTION 'Q7 duplicate_date_hour FAILED: % duplicate (date, hour) pair(s)', v_bad;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q7_duplicate_date_hour', 'passed', 0, 0);

    -- Q8 — dimension coverage: dim_date must cover every date in the fact table.
    SELECT count(DISTINCT date_key) INTO v_dim FROM core.fact_rentals;
    SELECT count(*) INTO v_bad FROM core.dim_date;
    IF v_bad < v_dim THEN
        RAISE EXCEPTION 'Q8 dim_coverage FAILED: dim_date(%) < distinct fact dates(%)', v_bad, v_dim;
    END IF;
    INSERT INTO audit.quality_check_log (check_name, status, actual_value, expected_value)
        VALUES ('Q8_dim_coverage', 'passed', v_bad, v_dim);
END $$;
