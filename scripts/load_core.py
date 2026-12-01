"""Phase 3, Step 2: load the cleaned data into the relational core schema.

Run:  python -m scripts.load_core

Runs sql/03_load_core.sql, which builds core.dim_date from the distinct
dates in staging.clean_bike_hourly and loads core.fact_rentals from it.
Idempotent by design (see sql/03_load_core.sql): dimensions use
ON CONFLICT, the fact table is TRUNCATE + INSERT inside one transaction,
so running it twice on the same cleaned data produces exactly the same
rows — a requirement for the Phase 4 Kestra re-run demo.

Exit code 0 = loaded, 1 = failure (the transaction is rolled back, so
core is never left half-loaded).
"""
import logging
import sys
from pathlib import Path

from scripts import raw_store
from scripts.config import Settings

LOG_FORMAT = "%(asctime)s | LOAD | %(levelname)-7s | %(name)s | %(message)s"
log = logging.getLogger("load_core")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)
    s = Settings.from_env()
    conn = raw_store.connect(s)
    try:
        raw_store.apply_schema(conn, s.schema_sql)
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM staging.clean_bike_hourly")
            clean_count = cur.fetchone()[0]
        if clean_count == 0:
            log.error("Load FAILED: staging.clean_bike_hourly is empty — run python -m scripts.clean first")
            return 1
        log.info("Loading %d clean rows into core.*", clean_count)
        sql = Path("sql/03_load_core.sql").read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM core.fact_rentals")
            fact_count = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM core.dim_date")
            dim_count = cur.fetchone()[0]
        if fact_count != clean_count:
            log.error("Load FAILED: fact_rentals=%d, expected clean=%d", fact_count, clean_count)
            return 1
        log.info("Load SUCCESS: fact_rentals=%d dim_date=%d (clean=%d)", fact_count, dim_count, clean_count)
        return 0
    except Exception as exc:
        conn.rollback()
        log.exception("Load FAILED: %s", exc)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
