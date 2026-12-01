"""Generic SQL-file runner, used by the Kestra flow for the views step.

Run:  python -m scripts.run_sql sql/02_marts_views.sql

Executes the given .sql file in one transaction via psycopg2 and exits
1 on any SQL error, so Kestra sees the failure. This is how the flow
applies sql/02_marts_views.sql (CREATE OR REPLACE VIEW, idempotent)
without duplicating the SQL inside the flow YAML and without needing
the JDBC plugin or namespace-file uploads: the SQL file is already
baked into the ingestion image (Dockerfile copies sql/).
"""
import logging
import sys
from pathlib import Path

from scripts import raw_store
from scripts.config import Settings

LOG_FORMAT = "%(asctime)s | RUN-SQL | %(levelname)-7s | %(name)s | %(message)s"
log = logging.getLogger("run_sql")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python -m scripts.run_sql <path-to-sql-file>", file=sys.stderr)
        return 2
    sql_path = sys.argv[1]
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)
    s = Settings.from_env()
    conn = raw_store.connect(s)
    try:
        sql = Path(sql_path).read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
        log.info("SQL SUCCESS: %s", sql_path)
        return 0
    except Exception as exc:
        conn.rollback()
        log.exception("SQL FAILED: %s: %s", sql_path, exc)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
