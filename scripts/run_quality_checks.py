"""Phase 3, Step 4: post-load SQL data quality checks, with fail-fast handling.

Run:  python -m scripts.run_quality_checks

Runs sql/04_quality_checks.sql. That file raises a PostgreSQL EXCEPTION
on the first failed check, so a bad load can never be silently accepted.
This runner catches the exception, logs it to audit.quality_check_log
with status='failed' (the SQL file's own log rows are rolled back with
the failed transaction, so the failure is recorded here, outside it),
prints the clear error, and exits 1 — which is what stops the pipeline
in Phase 4: Kestra sees the non-zero exit and marks the task failed.

Exit code 0 = all checks passed, 1 = at least one check failed.
"""
import logging
import sys
from pathlib import Path

from scripts import raw_store
from scripts.config import Settings

LOG_FORMAT = "%(asctime)s | QUALITY | %(levelname)-7s | %(name)s | %(message)s"
log = logging.getLogger("quality")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)
    s = Settings.from_env()
    conn = raw_store.connect(s)
    try:
        raw_store.apply_schema(conn, s.schema_sql)
        sql = Path("sql/04_quality_checks.sql").read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
        log.info("Quality checks SUCCESS: all checks in sql/04_quality_checks.sql passed")
        return 0
    except Exception as exc:
        conn.rollback()
        message = str(exc).strip().splitlines()[0][:1000] if str(exc).strip() else "unknown quality failure"
        log.error("Quality checks FAILED: %s", message)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO audit.quality_check_log (check_name, status, error_message) "
                    "VALUES ('all_checks', 'failed', %s)", (message,))
            conn.commit()
        except Exception:
            conn.rollback()
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
