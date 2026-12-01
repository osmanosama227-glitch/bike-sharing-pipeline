"""Phase 3, Step 1: clean the raw layer and run pre-load checks.

Run:  python -m scripts.clean
      python -m scripts.clean --dry-run     # validate + count, write nothing

What it does, in order:
  1. Pre-load checks on staging.stg_bike_hourly (fail fast, exit 1):
     table exists, row count > 0, no duplicate `instant`, no blank fields
     in the columns the cleaning rules need. The raw table is NEVER
     modified — cleaning reads it and writes staging.clean_bike_hourly.
  2. Row-by-row cleaning with scripts/cleaning_rules.py. Bad rows go to
     audit.rejected_records (with the rule that rejected them); good rows
     go to staging.clean_bike_hourly, typed and scaled (temp x41, atemp
     x50, hum x100, windspeed x67). Suspect hum/atemp zeros become NULL
     and are flagged, windspeed 0 is kept — see cleaning_rules.py R7.
  3. Writes one row to audit.cleaning_log with raw / clean / rejected
     counts and the suspect-value counts, and prints a before/after
     summary. Exit code 0 = clean pass, 1 = failure (nothing is
     half-written: clean + rejected + log are one transaction).
"""
import argparse
import logging
import sys
from datetime import datetime, timezone

from scripts import raw_store
from scripts.cleaning_rules import EXPECTED_COLUMNS, Reject, clean_row
from scripts.config import Settings

LOG_FORMAT = "%(asctime)s | CLEAN | %(levelname)-7s | %(name)s | %(message)s"
log = logging.getLogger("clean")

CLEAN_COLUMNS = [
    "instant", "dteday", "season", "yr", "mnth", "hr", "holiday",
    "weekday", "workingday", "weathersit", "temp_c", "feels_like_c",
    "humidity_pct", "wind_speed", "casual", "registered", "cnt",
    "hum_was_zero", "atemp_was_zero", "windspeed_was_zero",
]


def _pre_load_checks(conn):
    """Fail fast before any cleaning. Raises ValueError with a clear message."""
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('staging.stg_bike_hourly')")
        if cur.fetchone()[0] is None:
            raise ValueError("pre-load check FAILED: staging.stg_bike_hourly does not exist — run ingestion first")
        cur.execute("SELECT count(*) FROM staging.stg_bike_hourly")
        raw_count = cur.fetchone()[0]
        if raw_count == 0:
            raise ValueError("pre-load check FAILED: staging.stg_bike_hourly is empty — run ingestion first")
        cur.execute("SELECT count(*) FROM (SELECT instant FROM staging.stg_bike_hourly "
                    "GROUP BY instant HAVING count(*) > 1) d")
        dup_instant = cur.fetchone()[0]
        if dup_instant:
            raise ValueError("pre-load check FAILED: %d duplicate instant value(s) in staging" % dup_instant)
        # Blank-field check across the 17 source columns.
        blanks = []
        for col in EXPECTED_COLUMNS:
            cur.execute(
                "SELECT count(*) FROM staging.stg_bike_hourly WHERE %s IS NULL OR trim(%s) = ''" % (col, col))
            n = cur.fetchone()[0]
            if n:
                blanks.append((col, n))
        if blanks:
            raise ValueError("pre-load check FAILED: blank values in staging: %s" % blanks)
    log.info("Pre-load checks passed: %d raw rows, no duplicate instant, no blank fields", raw_count)
    return raw_count


def main() -> int:
    ap = argparse.ArgumentParser(description="Clean staging.stg_bike_hourly into staging.clean_bike_hourly")
    ap.add_argument("--dry-run", action="store_true", help="validate and count only, write nothing")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)
    s = Settings.from_env()
    started = datetime.now(timezone.utc)
    log.info("Cleaning started at %s (dry_run=%s)", started.isoformat(), args.dry_run)

    conn = raw_store.connect(s)
    try:
        raw_store.apply_schema(conn, s.schema_sql)
        raw_count = _pre_load_checks(conn)

        with conn.cursor() as cur:
            cur.execute("SELECT %s FROM staging.stg_bike_hourly ORDER BY instant::int"
                        % ", ".join(EXPECTED_COLUMNS))
            rows = cur.fetchall()

        cleaned, rejected, counters = [], [], {
            "hum_null": 0, "atemp_null": 0, "windspeed_zero": 0,
        }
        seen = set()
        for values in rows:
            row = dict(zip(EXPECTED_COLUMNS, values))
            if row["instant"] in seen:  # defence in depth; pre-load check already covers this
                rejected.append((row, "duplicate_instant"))
                continue
            seen.add(row["instant"])
            try:
                clean, flags = clean_row(row)
            except Reject as exc:
                rejected.append((row, exc.rule))
                continue
            cleaned.append(clean)
            counters["hum_null"] += int(flags["hum_was_zero"])
            counters["atemp_null"] += int(flags["atemp_was_zero"])
            counters["windspeed_zero"] += int(flags["windspeed_was_zero"])

        log.info("Cleaning result: raw=%d clean=%d rejected=%d hum_null=%d atemp_null=%d windspeed_zero=%d",
                 raw_count, len(cleaned), len(rejected),
                 counters["hum_null"], counters["atemp_null"], counters["windspeed_zero"])
        for rule in sorted({r for _, r in rejected}):
            log.info("Rejected by %s: %d rows", rule, sum(1 for _, r in rejected if r == rule))
        if len(cleaned) + len(rejected) != raw_count:
            raise ValueError("row-count reconciliation FAILED: clean(%d) + rejected(%d) != raw(%d)"
                             % (len(cleaned), len(rejected), raw_count))
        if not cleaned:
            raise ValueError("cleaning FAILED: 0 clean rows from %d raw rows" % raw_count)

        if args.dry_run:
            log.info("DRY RUN: nothing written. Cleaning SUCCESS (dry run)")
            return 0

        # One transaction: replace the clean table + rejected records + log.
        with conn.cursor() as cur:
            cur.execute("TRUNCATE staging.clean_bike_hourly")
            cur.execute("TRUNCATE audit.rejected_records")
            from psycopg2.extras import execute_values
            execute_values(
                cur,
                "INSERT INTO staging.clean_bike_hourly (%s) VALUES %%s" % ", ".join(CLEAN_COLUMNS),
                [tuple(c[col] for col in CLEAN_COLUMNS) for c in cleaned],
                page_size=5000)
            if rejected:
                import json
                execute_values(
                    cur,
                    "INSERT INTO audit.rejected_records (source_instant, failed_rule, raw_record) VALUES %s",
                    [(int(r["instant"]) if str(r["instant"]).strip().lstrip("-").isdigit() else None,
                      rule, json.dumps(r, default=str)) for r, rule in rejected],
                    page_size=1000)
            cur.execute(
                "INSERT INTO audit.cleaning_log "
                "(status, raw_count, clean_count, rejected_count, hum_null_count, "
                " atemp_null_count, windspeed_zero_count, error_message) "
                "VALUES ('success', %s, %s, %s, %s, %s, %s, NULL)",
                (raw_count, len(cleaned), len(rejected),
                 counters["hum_null"], counters["atemp_null"], counters["windspeed_zero"]))
        conn.commit()
        log.info("Cleaning SUCCESS: raw=%d clean=%d rejected=%d into staging.clean_bike_hourly",
                 raw_count, len(cleaned), len(rejected))
        return 0
    except Exception as exc:
        conn.rollback()
        log.exception("Cleaning FAILED: %s", exc)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO audit.cleaning_log "
                    "(status, raw_count, clean_count, rejected_count, error_message) "
                    "VALUES ('failed', NULL, NULL, NULL, %s)", (str(exc)[:1000],))
            conn.commit()
        except Exception:
            conn.rollback()
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
