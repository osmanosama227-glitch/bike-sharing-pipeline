# Data Quality — rules, thresholds, and failure behaviour

This is the single reference for every quality rule in Phase 3. The rules
are implemented in `scripts/cleaning_rules.py` (row level),
`scripts/clean.py` (pre-load checks), `sql/03_load_core.sql` (load) and
`sql/04_quality_checks.sql` (post-load checks). If a rule changes, change
it in code first, then update this file.

## Layers

| Layer | Table | Content |
|---|---|---|
| Raw | `staging.stg_bike_hourly` | 17 source columns, all TEXT, untouched by cleaning |
| Clean | `staging.clean_bike_hourly` | Typed, scaled, validated — output of `scripts/clean.py` |
| Core | `core.dim_date`, `core.dim_weather`, `core.fact_rentals` | Star schema, output of `sql/03_load_core.sql` |
| Marts | `marts.vw_hourly_demand`, `vw_weather_impact`, `vw_monthly_growth`, `vw_seasonal_demand` | Views on core |
| Audit | `audit.ingestion_log`, `audit.cleaning_log`, `audit.quality_check_log`, `audit.rejected_records` | Run and rejection history |

Raw is never modified. Any clean row can be traced back to its raw row
by `instant`, and any rejected row is kept in `audit.rejected_records`
with the rule that rejected it.

## Cleaning rules (pre-load + row level)

| ID | Rule | Action on violation |
|---|---|---|
| R1 | No missing / blank values in any of the 17 columns | Reject row → `missing_value:<column>` |
| R2 | `instant` unique; no duplicate rows | Pre-load check fails the whole run; duplicate row rejected as `duplicate_instant` |
| R3 | Types parse: `dteday` YYYY-MM-DD, all other columns numeric | Reject row → `invalid_type:<column>` |
| R4 | Domains: season 1–4, yr 0–1, mnth 1–12, hr 0–23, holiday/workingday 0–1, weekday 0–6, weathersit 1–4, temp/atemp/hum/windspeed in [0, 1] | Reject row → `out_of_range:<column>` |
| R5 | Counts: casual, registered, cnt ≥ 0 and `cnt = casual + registered` | Reject row → `negative_count` / `count_mismatch` |
| R6 | Date consistency: yr + 2011 = year(dteday), mnth = month(dteday), weekday matches dteday (UCI 0 = Sunday), workingday consistent with weekend/holiday | Reject row → `date_mismatch` / `weekday_mismatch` / `workingday_mismatch` |
| R7a | `hum = 0` — 22 rows, all on 2011-03-10, temp 14–18 °C, neighbours hum 0.3–0.6 | **Not rejected.** Set `humidity_pct = NULL`, flag `hum_was_zero = true` |
| R7b | `atemp = 0` — 2 rows on 2011-01-22 (instants 481, 487), neighbours atemp 0.015–0.03 | **Not rejected.** Set `feels_like_c = NULL`, flag `atemp_was_zero = true` |
| R7c | `windspeed = 0` — 2,180 rows (12.5%), all temperatures | **Not rejected, value kept as 0.0.** Calm is physically plausible; nulling it would delete an eighth of the data. Flag `windspeed_was_zero = true` |
| R8 | Scaling: temp × 41 (°C), atemp × 50 (°C), hum × 100 (%), windspeed × 67 | Applied to every clean row, rounded to 2 decimals |

Why R7a/R7b are NULL and not dropped: the hour itself is real — the
rental counts for those hours are valid — only one sensor reading is
suspect. Dropping the row would lose real rentals; keeping a false 0
would bias humidity / feels-like averages down. NULL is the honest
value, and the flags make it auditable.

Why season names are NOT re-derived from the date: UCI season 1 runs
21 Dec–20 Mar, i.e. it covers the astronomical winter, but the UCI
dictionary calls it "Spring". `core.dim_date.season_name` follows the
UCI code, and this is documented, not silently "fixed".

## Post-load SQL checks (sql/04_quality_checks.sql)

| ID | Check | Threshold / expected |
|---|---|---|
| Q1 | Raw vs clean: clean + rejected = raw | Exact equality |
| Q2 | Fact count = clean count | Exact equality |
| Q3 | PK uniqueness: no duplicate `rental_id` | 0 duplicates |
| Q4 | FK integrity: every fact row joins to `dim_date` and `dim_weather` | 0 orphans |
| Q5 | Nulls: keys and counts never NULL; humidity NULL ≤ 30, feels-like NULL ≤ 5 | 0 / ≤ 30 / ≤ 5 |
| Q6 | Ranges: hr 0–23, counts ≥ 0, `total = casual + registered`, temp −10…50 °C, humidity 0–100 %, wind 0–67 | 0 violations |
| Q7 | No duplicate (date, hour) | 0 duplicates |
| Q8 | Dimension coverage: `dim_date` covers every fact date | dim dates ≥ distinct fact dates |

## Failure behaviour (fail fast)

- **Pre-load failure** (`scripts/clean.py`): missing staging table, empty
  staging, duplicate `instant`, or blank fields → log to
  `audit.cleaning_log` with status `failed`, print the error, exit 1.
  Nothing is written to the clean table.
- **Cleaning failure**: clean + rejected ≠ raw, or 0 clean rows → same
  as above, the whole transaction is rolled back.
- **Load failure** (`scripts/load_core.py`): fact count ≠ clean count,
  or any SQL error → transaction rolled back, exit 1.
- **Quality failure** (`scripts/run_quality_checks.py`): the first
  failing check raises a PostgreSQL `EXCEPTION` with the actual vs
  expected counts, the transaction rolls back, the runner writes the
  error to `audit.quality_check_log` (status `failed`) and exits 1.
  In Phase 4, Kestra sees the non-zero exit and marks the task failed.
- **Pass**: every check is logged to `audit.quality_check_log` with
  status `passed` and its actual / expected values.

## Verified results on the real dataset (run 2026-12-01, CSV harness)

| Measure | Value |
|---|---|
| Raw rows (`staging.stg_bike_hourly`) | 17,379 |
| Clean rows (`staging.clean_bike_hourly`) | 17,379 |
| Rejected rows | 0 |
| Fact rows (`core.fact_rentals`, expected after load) | 17,379 |
| Distinct dates (`core.dim_date`, expected) | 731 |
| Humidity NULL (all 2011-03-10) | 22 |
| Feels-like NULL (2011-01-22, instants 481, 487) | 2 |
| Windspeed = 0, kept | 2,180 |
| Total rentals (sum of `cnt`) | 3,292,679 |
| Missing hours (17,544 possible − 17,379 present) | 165 — hours are absent, not recorded as 0; averages in the marts are per observed hour, see `docs/phase3_notes.md` |

## Bad-data test

`python -m scripts.test_quality_fail --scenario duplicate_pk`
(or `negative_count`, `count_mismatch`, `invalid_temperature`,
`missing_fact_row`) inserts / updates / deletes a bad row in a
transaction, runs the quality checks, expects them to fail, then rolls
back and verifies the fact count is unchanged. Exit 0 means the test
passed — the checks caught the bad data and nothing leaked.

The first three scenarios are caught by the table itself (PK,
`casual >= 0` CHECK, `chk_total`) before the SQL checks run — that is
also a pass, and the script says so. The last two bypass the table
constraints and prove the SQL checks themselves work:
`invalid_temperature` (temperature_c = 999) is caught by Q6
`valid_ranges`, and `missing_fact_row` (one fact row deleted) is
caught by Q2 `fact_count`. A separate direct test also proved the
runner fails fast: after deleting one fact row and committing,
`python -m scripts.run_quality_checks` exits 1 with
`Q2 fact_count FAILED: fact_rentals(17378) != clean(17379)`, and
re-running `load_core` restores a passing run.
