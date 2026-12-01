"""Phase 3, Step 5: intentional bad-data test — prove the quality checks catch errors.

Run:  python -m scripts.test_quality_fail
      python -m scripts.test_quality_fail --scenario duplicate_pk
      python -m scripts.test_quality_fail --scenario negative_count
      python -m scripts.test_quality_fail --scenario count_mismatch
      python -m scripts.test_quality_fail --scenario invalid_temperature
      python -m scripts.test_quality_fail --scenario missing_fact_row

What it does: inside ONE transaction it inserts / updates / deletes a
deliberately bad row in core.fact_rentals (duplicate rental_id, a
negative casual count, a total that does not equal casual + registered,
a temperature of 999 °C, or a deleted fact row), then runs
sql/04_quality_checks.sql and expects it to fail. The transaction is
then ROLLED BACK, so core is exactly as it was before the test — row
counts are verified before and after to prove nothing leaked.

Exit code 0 = the test behaved as expected (checks caught the bad data
AND the rollback restored the counts). Exit code 1 = the checks did NOT
catch the bad data, or the rollback did not restore the counts — that
is itself a failure of the quality gate and must be fixed.
"""
import argparse
import logging
import sys
from pathlib import Path

from scripts import raw_store
from scripts.config import Settings

LOG_FORMAT = "%(asctime)s | TEST-FAIL | %(levelname)-7s | %(name)s | %(message)s"
log = logging.getLogger("test_quality_fail")

SCENARIOS = {
    # (description, SQL that inserts the bad row — uses an existing date_key)
    "duplicate_pk": (
        "duplicate rental_id (PK)",
        "INSERT INTO core.fact_rentals "
        "(rental_id, date_key, hour_of_day, weather_key, casual, registered, total_rentals) "
        "SELECT rental_id, date_key, hour_of_day, weather_key, casual, registered, total_rentals "
        "FROM core.fact_rentals LIMIT 1",
    ),
    "negative_count": (
        "negative casual count",
        "INSERT INTO core.fact_rentals "
        "(rental_id, date_key, hour_of_day, weather_key, casual, registered, total_rentals) "
        "SELECT 999999001, date_key, 0, 1, -5, 10, 5 FROM core.dim_date LIMIT 1",
    ),
    "count_mismatch": (
        "total_rentals != casual + registered",
        "INSERT INTO core.fact_rentals "
        "(rental_id, date_key, hour_of_day, weather_key, casual, registered, total_rentals) "
        "SELECT 999999002, date_key, 1, 1, 10, 10, 999 FROM core.dim_date LIMIT 1",
    ),
    # These two bypass the table CHECKs / PK, so they prove the SQL
    # quality checks themselves (not just the constraints) catch bad data:
    # Q6 catches temperature_c = 999 (no CHECK on temperature_c in the
    # fact table), Q2 catches a fact row deleted after the load.
    "invalid_temperature": (
        "temperature_c = 999 (outside Q6 range -10..50, no table CHECK)",
        "UPDATE core.fact_rentals SET temperature_c = 999 "
        "WHERE rental_id = (SELECT min(rental_id) FROM core.fact_rentals)",
    ),
    "missing_fact_row": (
        "one fact row deleted (fact count != clean count, Q2)",
        "DELETE FROM core.fact_rentals "
        "WHERE rental_id = (SELECT min(rental_id) FROM core.fact_rentals)",
    ),
}


def main() -> int:
    ap = argparse.ArgumentParser(description="Intentional bad-data test for the quality checks")
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), default="duplicate_pk")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)
    description, bad_sql = SCENARIOS[args.scenario]
    log.info("Bad-data test: %s (%s)", args.scenario, description)

    s = Settings.from_env()
    conn = raw_store.connect(s)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM core.fact_rentals")
            before = cur.fetchone()[0]
        if before == 0:
            log.error("Test cannot run: core.fact_rentals is empty — run clean + load first")
            return 1

        quality_sql = Path("sql/04_quality_checks.sql").read_text(encoding="utf-8")
        caught = None
        with conn.cursor() as cur:
            try:
                cur.execute(bad_sql)
            except Exception as exc:
                # The DB constraint itself caught it (PK / CHECK) — also a
                # valid catch, but record it separately from the SQL checks.
                caught = "constraint: %s" % str(exc).strip().splitlines()[0]
                conn.rollback()
                log.info("Bad row was rejected by a DB constraint before the quality checks ran: %s", caught)
            else:
                try:
                    cur.execute(quality_sql)
                except Exception as exc:
                    caught = "quality_check: %s" % str(exc).strip().splitlines()[0]
                finally:
                    conn.rollback()
        if not caught:
            log.error("TEST FAILED: quality checks did NOT catch the bad data (%s)", description)
            return 1
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM core.fact_rentals")
            after = cur.fetchone()[0]
        if after != before:
            log.error("TEST FAILED: rollback did not restore counts (before=%d after=%d)", before, after)
            return 1
        log.info("TEST PASSED: bad data caught (%s); counts restored (fact_rentals=%d)", caught, after)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
