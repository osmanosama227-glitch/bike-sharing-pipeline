# Phase 3 notes: cleaning, relational modelling, PostgreSQL & data quality

## 1. What was built

| Step | Files | What it does |
|---|---|---|
| Cleaning rules (pure, testable) | `scripts/cleaning_rules.py`, `scripts/test_cleaning.py` | One function, `clean_row()`, per raw row. 11 unit tests, no DB needed: `python -m scripts.test_cleaning` |
| Cleaning + pre-load checks | `scripts/clean.py` | Reads `staging.stg_bike_hourly`, never modifies it. Writes `staging.clean_bike_hourly` + `audit.rejected_records` + `audit.cleaning_log` in one transaction. Exit 1 on failure |
| Relational load | `scripts/load_core.py`, `sql/03_load_core.sql` | Builds `core.dim_date` (ON CONFLICT) and `core.fact_rentals` (TRUNCATE + INSERT, one transaction). Idempotent |
| Analytical views | `sql/02_marts_views.sql` (Phase 1, unchanged) | `vw_hourly_demand` (Q1), `vw_weather_impact` (Q2), `vw_monthly_growth` + `vw_seasonal_demand` (Q3) — all JOIN fact to dimensions |
| Quality checks | `scripts/run_quality_checks.py`, `sql/04_quality_checks.sql` | 8 checks (Q1–Q8, see `DATA_QUALITY.md`). First failure raises EXCEPTION, rolls back, runner exits 1 |
| Bad-data test | `scripts/test_quality_fail.py` | Inserts a duplicate PK / negative count / count mismatch in a transaction, expects the checks to fail, rolls back, verifies counts |

Run the whole Phase 3 pipeline:

```bash
docker compose up -d --build
docker compose run --rm ingestion python -m scripts.ingest
docker compose run --rm ingestion python -m scripts.clean
docker compose run --rm ingestion python -m scripts.load_core
docker compose run --rm ingestion python -m scripts.run_quality_checks
docker compose run --rm ingestion python -m scripts.test_cleaning
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario duplicate_pk
```

The ingestion image already copies `scripts/` and `sql/`, so no new
service is needed for Phase 3 — the same container runs every step.
`requirements.txt` now includes `pandas`, because `scripts/profile_raw.py`
imports it and it was missing from the image in Phase 2.

## 2. Cleaning decisions (before / after)

Verified against the real `hour.csv` (CSV harness + unit tests, 2026-12-01):

| Measure | Before (raw) | After (clean) |
|---|---|---|
| Rows | 17,379 | 17,379 |
| Rejected rows | — | 0 |
| Missing values | 0 | 0 |
| Duplicate `instant` / duplicate rows | 0 / 0 | 0 / 0 |
| `cnt != casual + registered` | 0 | 0 (enforced by CHECK) |
| `humidity_pct` NULL | — (hum = 0 in 22 rows) | 22 — all 2011-03-10, sensor fault, see below |
| `feels_like_c` NULL | — (atemp = 0 in 2 rows) | 2 — 2011-01-22, instants 481 and 487 |
| `wind_speed` = 0, kept | 2,180 rows | 2,180 rows, flagged `windspeed_was_zero` |
| Types | All TEXT (`dteday` text, `temp` 0.24, …) | `dteday` DATE, counts INTEGER, temp/feels/hum/wind NUMERIC, scaled ×41 / ×50 / ×100 / ×67 |
| Distinct dates | 731 | 731 in `core.dim_date` |
| Total rentals | 3,292,679 | 3,292,679 in `core.fact_rentals` |

No rows were dropped. That is the correct outcome for this dataset:
profiling in Phase 2 already showed no missing values, no duplicates
and no count mismatches — the cleaning work here is type casting,
scaling, date-consistency validation, and the three suspect-sensor
decisions, all of which are recorded per row in the `*_was_zero` flags.

- **hum = 0 (22 rows, 2011-03-10):** temp that day is 14–18 °C and
  neighbouring days have hum 0.3–0.6, so 0 % humidity is a sensor
  fault, not dry air. Set to NULL, keep the row and its rentals.
- **atemp = 0 (2 rows, 2011-01-22):** neighbours are 0.015–0.03
  (0.75–1.5 °C), so 0 °C is a dropped reading. Set to NULL.
- **windspeed = 0 (2,180 rows, 12.5 %):** kept as 0.0. Calm is
  physically plausible, and nulling an eighth of the data would be
  worse than the small bias of treating a possible sensor floor as
  calm. Flagged, not hidden.
- **165 missing hours:** 17,379 of 17,544 possible hours are present;
  only 655 of 731 days have all 24 hours. The emptiest days are
  2012-10-29 (1 hour) and 2011-01-27 (8 hours). Hours are absent, not
  recorded as 0, so **no rows are invented**. Averages in the marts
  are per observed hour (`hours_observed` is in the views for this
  reason); totals are sums over observed hours only.
- **Season labels:** UCI season 1 runs 21 Dec–20 Mar, so it is not the
  astronomical spring. `season_name` follows the UCI code
  (1 Spring, 2 Summer, 3 Fall, 4 Winter) — see `DATA_QUALITY.md` R8.
- **Weather 4:** only 3 rows. `vw_weather_impact` keeps
  `hours_observed` so no conclusion is drawn from 3 hours.

## 3. Schema / ER diagram

```mermaid
erDiagram
    staging_stg_bike_hourly ||--o{ staging_clean_bike_hourly : "cleaned by scripts/clean.py, keyed by instant"
    staging_clean_bike_hourly }o--|| core_dim_date : "dteday -> date_key"
    staging_clean_bike_hourly }o--|| core_dim_weather : "weathersit -> weather_key"
    core_dim_date ||--o{ core_fact_rentals : "date_key"
    core_dim_weather ||--o{ core_fact_rentals : "weather_key"
    core_fact_rentals {
        int rental_id PK "instant"
        date date_key FK
        smallint hour_of_day
        smallint weather_key FK
        numeric temperature_c
        numeric feels_like_c
        numeric humidity_pct
        numeric wind_speed
        int casual
        int registered
        int total_rentals
    }
    core_dim_date {
        date date_key PK
        smallint calendar_year
        smallint calendar_month
        smallint weekday
        smallint season_code
        boolean is_holiday
        boolean is_working_day
        boolean is_weekend
    }
    core_dim_weather {
        smallint weather_key PK
        text weather_label
    }
```

Why a star schema, not fully normalised tables: the three project
questions are all aggregations by date, hour, weather and temperature
band. A fact table with two small dimensions makes every JOIN a
two-table join (`fact JOIN dim_date`, `fact JOIN dim_weather`), which
is exactly what the views in `sql/02_marts_views.sql` do. A separate
`dim_season` or `dim_time` would add joins without adding information
— `hour_of_day` stays in the fact table, season attributes live in
`dim_date`. Keys: `fact_rentals.rental_id` is the source `instant`
(PK), `uq_date_hour (date_key, hour_of_day)` is the business key,
and both FKs are enforced by the database, not just by convention.

## 4. SQL: JOINs and views

- Q1 `marts.vw_hourly_demand`: `fact_rentals JOIN dim_date` — average
  rentals by hour and day type (Working day / Weekend / Holiday).
- Q2 `marts.vw_weather_impact`: `fact_rentals JOIN dim_weather` —
  average casual / registered / total by weather label and temperature
  band, with `hours_observed`.
- Q3 `marts.vw_monthly_growth`: `fact_rentals JOIN dim_date`, monthly
  totals, registered share, and year-over-year growth with
  `LAG(total, 12)`. `marts.vw_seasonal_demand`: same join, grouped by
  season code and year.

Live demo queries (run in pgAdmin / psql after the load):

```sql
SELECT count(*) FROM staging.stg_bike_hourly;   -- 17379
SELECT count(*) FROM staging.clean_bike_hourly; -- 17379
SELECT count(*) FROM core.fact_rentals;         -- 17379
SELECT count(*) FROM core.dim_date;             -- 731
SELECT * FROM audit.cleaning_log ORDER BY log_id DESC LIMIT 1;
SELECT * FROM audit.quality_check_log ORDER BY log_id DESC LIMIT 8;
SELECT * FROM marts.vw_hourly_demand ORDER BY hour_of_day, day_type LIMIT 6;
```

## 5. Quality checks and the bad-data test

All 8 checks are in `sql/04_quality_checks.sql` and documented with
thresholds in `DATA_QUALITY.md`. Clean pass: every check logs
`passed` to `audit.quality_check_log`. Bad-data test:

```bash
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario duplicate_pk
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario negative_count
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario count_mismatch
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario invalid_temperature
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario missing_fact_row
```

Each scenario inserts / updates / deletes the bad row, runs the checks,
expects failure, rolls back, and verifies `core.fact_rentals` still has
17,379 rows.
For `duplicate_pk`, `negative_count` and `count_mismatch` the database
CHECK / PK may reject the insert before the SQL checks run — that is
also a pass, and the script says so in its log. `invalid_temperature`
and `missing_fact_row` bypass the table constraints and are caught by
the SQL checks themselves (Q6 and Q2 respectively), so the quality
gate is proved twice over. The point for the TA is the same either
way: bad data cannot enter core, and the pipeline halts instead of
silently loading it.

Verified end-to-end on 2026-12-01 against a real PostgreSQL
(live UCI download, `http_200`, sha256
`e03de4ee…504f`): ingest 17,379 → clean 17,379 / 0 rejected →
load 17,379 fact / 731 dim → views → quality Q1–Q8 passed, then all
five bad-data scenarios passed, then a second clean + load + quality
run passed again with identical counts (17,379 / 17,379 / 731).
A direct fail-fast test also passed: after deleting one fact row,
`run_quality_checks` exited 1 with
`Q2 fact_count FAILED: fact_rentals(17378) != clean(17379)`, and
re-loading restored the pass.
