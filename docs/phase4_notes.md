# Phase 4 notes: Kestra orchestration & automation

## 1. What was added

| Item | File | What it does |
|---|---|---|
| Kestra service | `docker-compose.yml` (services `kestra` + `kestra-postgres`) | Kestra 2.0, pinned `kestra/kestra:v2.0`, `server standalone --flow-path /flows`, UI on http://localhost:8080 |
| Kestra metadata DB | `kestra-postgres` service | Its OWN Postgres 16 database `kestra` — never the project's `bike_sharing` DB (see §2) |
| End-to-end flow | `flows/main_pipeline.yaml` | `ingest -> clean -> load_core -> create_views -> quality_checks`, cron `0 7 * * *` Africa/Cairo |
| Views runner | `scripts/run_sql.py` | Generic `python -m scripts.run_sql <file.sql>` used by the `create_views` task |
| Image fallback | `Dockerfile` | Now also copies `data/raw/hour.csv`, so Kestra script tasks have the local fallback even without a `./data` mount |
| `.dockerignore` fix | `.dockerignore` | The old `data/` line excluded `data/raw/hour.csv` from the build context, so `docker compose build` failed with `"/data/raw/hour.csv": not found` (found live, Dec 2, 2026). Now excludes `data/landing/` and `data/raw/*` except `data/raw/hour.csv` |
| Secrets | `.env.example` (`POSTGRES_PASSWORD_B64`) | Base64 of `POSTGRES_PASSWORD`, read by Kestra as `SECRET_POSTGRES_PASSWORD` for `secret('POSTGRES_PASSWORD')` in the flow |

No other Phase 3 code was changed for Kestra — the flow reuses the
exact modules the team already runs by hand. That is deliberate: one
code path, tested by hand and by Kestra, instead of a second copy of
the SQL inside the YAML.

## 2. Why Kestra is set up this way

- **Version pinned to v2.0, not `latest`.** `latest` silently changes
  major version, and Kestra 2.0 (released 2026-09-08, current docs)
  renamed several 1.x task types — e.g. the old
  `io.kestra.plugin.docker.Run` is not in the 2.0 plugin index, and
  `ForEach` became `Loop`. If the course tutorial video is 1.x, the
  flow below still uses only task types that exist in 2.0; do not
  downgrade to `latest` or copy 1.x Zoomcamp snippets without checking
  them against https://kestra.io/docs.
- **Separate `kestra-postgres` service.** Kestra needs its own
  database. The project's `postgres` volume was already initialised
  as `bike_sharing` / `bike_user`, and the Postgres image only creates
  one DB/user on first init, so pointing Kestra at that service would
  need a manual `CREATE DATABASE kestra` after every
  `docker compose down -v`. A second service (own volume, no published
  port, on `bike_net`) avoids that and keeps Kestra's tables out of
  the project DB.
- **Postgres 16, not 18.** The official Kestra compose file uses
  `postgres:18`. Do not copy that: a volume initialised on 16 cannot
  be opened by 17/18, and the project DB is 16.
- **Full Kestra image, not `-slim`.** The full image already includes
  the script and Docker plugins, so nothing needs to be downloaded
  on first run.
- **Script tasks, Docker task runner, `bike-ingestion:phase3` image.**
  Each task is `io.kestra.plugin.scripts.python.Commands` with
  `containerImage: bike-ingestion:phase3`, `pullPolicy: NEVER`
  (built locally by `docker compose build`). The Process runner was
  not used — the Kestra JVM image has no Python / psycopg2. The
  Docker plugin (`docker.cli.Run`) was not used for the pipeline
  steps — Kestra's own guidance is to use a script task + Docker
  task runner for running a script, not the Docker plugin.
- **No JDBC task, no namespace-file upload.** The SQL files
  (`sql/03_load_core.sql`, `sql/04_quality_checks.sql`,
  `sql/02_marts_views.sql`) are executed by the Python modules
  (`load_core.py`, `run_quality_checks.py`, `run_sql.py`), which are
  already in the image. A JDBC `Queries` task would need the same SQL
  either inlined in the YAML (a second copy that drifts) or uploaded
  as a namespace file (`read('nsfile:///…')`) on every change.
- **`networkMode: bike-sharing-pipeline_bike_net`.** Script-task
  containers are launched by the Docker daemon, not by Compose, so
  they do not automatically join `bike_net` and cannot resolve
  `postgres` by service name. This setting puts them on the Compose
  network. **Confirm it on the lab machine with
  `docker network ls`** — the name comes from `name:
  bike-sharing-pipeline` + network `bike_net`. If it is wrong, tasks
  fail with "could not translate host name postgres".
- **Resources:** Kestra needs ≥ 4 GiB RAM / 2 vCPUs. In Docker
  Desktop, give it at least that before the demo.

## 3. Flow structure

```
main_pipeline  (namespace: bike_sharing)
  ingest           python -m scripts.ingest              (retry: 3x, download can fail)
    -> clean       python -m scripts.clean
    -> load_core   python -m scripts.load_core
    -> create_views python -m scripts.run_sql sql/02_marts_views.sql
    -> quality_checks python -m scripts.run_quality_checks   (no retry — a retry would mask a failure)
  trigger: daily, cron "0 7 * * *", timezone Africa/Cairo
```

Tasks run strictly in order; by default a failed task stops all
downstream tasks and the execution ends `FAILED` (red in the UI).
No task has `allowFailure: true`.

## 4. Schedule

```yaml
triggers:
  - id: daily
    type: io.kestra.plugin.core.trigger.Schedule
    cron: "0 7 * * *"
    timezone: Africa/Cairo
```

Daily at 07:00 Cairo time. Schedules default to UTC, so `timezone`
is set explicitly. `allowConcurrent` defaults to `false` — a
scheduled run will not start while the previous one is still running.

## 5. Idempotency — how a second run creates no duplicates

Kestra has no built-in idempotency; it is in the tasks:

| Step | Mechanism |
|---|---|
| Ingestion | `TRUNCATE staging.stg_bike_hourly` + `INSERT` in one transaction (Phase 2) |
| Cleaning | `TRUNCATE staging.clean_bike_hourly` + `INSERT`, and `TRUNCATE audit.rejected_records`, in one transaction |
| Load — dimensions | `INSERT … ON CONFLICT (date_key) DO UPDATE` for `dim_date`; `dim_weather` seeded with `ON CONFLICT DO NOTHING` |
| Load — fact | `TRUNCATE core.fact_rentals` + `INSERT … SELECT` in one transaction (`sql/03_load_core.sql`) |
| Views | `CREATE OR REPLACE VIEW` |
| Quality checks | Read-only checks; they write only to `audit.quality_check_log` |

Live proof (run this in the lab, after the second run):

```sql
SELECT count(*) FROM core.fact_rentals;         -- 17,379 both times
SELECT count(*) FROM staging.clean_bike_hourly; -- 17,379 both times
SELECT count(*) FROM core.dim_date;             -- 731 both times
SELECT count(*) FROM staging.stg_bike_hourly;   -- 17,379 both times
```

## 6. How to run it (lab machine, Windows + Docker Desktop)

```powershell
Copy-Item .env.example .env
# Edit .env: set POSTGRES_PASSWORD, PGADMIN passwords, then set
# POSTGRES_PASSWORD_B64 to the base64 of POSTGRES_PASSWORD:
#   [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('your_password'))

docker compose up -d --build
docker compose ps            # postgres + kestra-postgres healthy, kestra running
docker network ls            # confirm bike-sharing-pipeline_bike_net exists
```

Open http://localhost:8080 — the flow `bike_sharing.main_pipeline`
should already be listed, because Kestra starts with
`--flow-path /flows`. If it is not listed, import it in the UI
(Flows → Import) or run:
`docker compose exec kestra kestractl flows deploy /flows --namespace bike_sharing --override`
— then click **Execute** on the flow.

Watch the topology / Gantt view: each task turns green in order,
with per-task logs. Then:

1. **Second run:** Execute again, then run the four `count(*)` queries
   above in pgAdmin — all counts unchanged (17,379 / 17,379 / 731).
2. **Failed-task log:** run the bad-data test by hand first
   (`docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario duplicate_pk`),
   or trigger a failure by stopping `postgres` and executing the flow —
   the failing task shows red, downstream tasks stay grey (not run),
   and its log shows the exact error. In the UI: Executions → the
   failed execution → the red task → Logs.
3. **Scheduled run:** the trigger fires daily at 07:00 Cairo time;
   check Executions the next morning, or change the cron temporarily
   to `*/5 * * * *` to see a scheduled execution within 5 minutes,
   then change it back.

## 7. Error-debugging workflow

| Symptom | Likely cause | Fix |
|---|---|---|
| Flow not listed in the UI | `--flow-path` did not load, or Kestra started before `./flows` was mounted | `docker compose logs kestra`, restart kestra, or import the YAML in the UI |
| `could not translate host name "postgres"` | Wrong `networkMode` in the flow | `docker network ls`, fix `networkMode` in `flows/main_pipeline.yaml`, restart Kestra (flow reloads from `/flows`) |
| `pullPolicy NEVER` / image not found | `bike-ingestion:phase3` was never built locally | `docker compose build ingestion` (or `docker compose up -d --build`) |
| Task fails with a secret error / empty password | `SECRET_POSTGRES_PASSWORD` missing or not base64 | Regenerate it from `.env`, `docker compose up -d` to restart Kestra (secrets are read at startup only) |
| `ModuleNotFoundError: No module named 'scripts'` | Kestra script tasks do not start in the image `WORKDIR /app` | Prefix every command with `cd /app &&` (already fixed in `flows/main_pipeline.yaml`) |
| Build fails: `"/data/raw/hour.csv": not found` | `.dockerignore` excluded `data/` | Exclude `data/landing/` and `data/raw/*` except `data/raw/hour.csv` (already fixed) |
| `docker pull` fails via SSH: "A specified logon session does not exist" | Windows credential helper needs an interactive logon | Run `docker compose up -d --build` from an interactive PowerShell, or from a Scheduled Task set to run only when the user is logged on |
| Kestra container exits / OOM | Docker Desktop RAM < 4 GiB | Raise Docker Desktop memory to at least 6 GiB, restart Docker |
| Quality-checks task red, others green | Real data-quality failure — this is the gate working | Read the task log (it names the check, e.g. `Q2 fact_count FAILED: …`), fix the data / load, re-run. Do NOT add a retry to this task |
| `docker.sock` errors on Windows | Docker Desktop not running, or WSL integration off | Start Docker Desktop, enable WSL integration for the project distro |

## 8. Live test on a real Docker machine — Dec 2, 2026 (Osman's laptop, Windows + Docker Desktop)

Kestra **was** run live, the evening before the lab, on
`C:\Users\Mano\source\repos\bike-sharing-pipeline`. What happened,
including the two bugs the live run caught:

- `docker compose up -d --build` pulled Kestra 2.0.14 (10.7 GB image),
  Postgres 16, pgAdmin 8.14. Note: pulling via SSH fails on the
  Windows credential helper (`A specified logon session does not
  exist`), so the compose command was run from a Scheduled Task
  (`BikePipelineUp`, interactive session) instead.
- Bug 1 — `.dockerignore` had `data/`, which hid `data/raw/hour.csv`
  from the build context: `"/data/raw/hour.csv": not found`. Fixed
  (see §1 table), build then passed.
- All containers Up and healthy; ingestion container succeeded
  17,379 rows, sha256 `e03de4ee…`, network
  `bike-sharing-pipeline_bike_net` confirmed.
- Kestra 2.0 requires a first admin account in the UI
  (http://localhost:8080) before any flow can run — the API returns
  401 until then.
- Bug 2 — first two executions FAILED at `ingest` (22:23 and 22:34
  UTC, 3 attempts each): `ModuleNotFoundError: No module named
  'scripts'`. Kestra script tasks run in Kestra's own working
  directory, not the image `WORKDIR /app`. Fixed: every command in
  `flows/main_pipeline.yaml` is now `cd /app && python -m …`, plus
  `pythonVersion: "3.12"`. Kestra was restarted and the flow reloaded.
- After the fix, **three consecutive SUCCESS executions**:
  22:36, 22:47 and 22:51 UTC (00:36, 00:47, 00:51 Cairo). Counts
  after every run, verified by `psql` on the host:
  raw 17,379, clean 17,379, fact 17,379, dim_date 731, rejected 0.
  No duplicates — idempotency proven live, not just by hand.
- Docker Desktop memory on that laptop is only ~3.5 GiB (Kestra
  JVM max 1786 MB) — tight, but the runs completed. Raise it to
  at least 6 GiB for the lab if possible.

What was verified before that, in this workspace (no Docker here):
- `flows/main_pipeline.yaml` and `docker-compose.yml` parse as valid
  YAML, task order is ingest → clean → load_core → create_views →
  quality_checks, and the cron trigger is `0 7 * * *` Africa/Cairo.
- All SQL files parse as valid PostgreSQL (`pglast`).
- The cleaning rules pass 11 unit tests and reproduce the real
  counts on `hour.csv` (17,379 clean, 0 rejected, 22 hum NULL,
  2 atemp NULL, 2,180 windspeed 0).
- The full Python pipeline (ingest → clean → load → views →
  quality) was tested end-to-end against a real PostgreSQL on
  2026-12-01, live UCI download included: all steps exit 0, Q1–Q8
  pass twice, all five bad-data scenarios pass, a second clean +
  load run is idempotent (17,379 / 17,379 / 731), and the quality
  runner exits 1 with a clear Q2 message when a fact row is deleted.

## 9. Screenshots — live evidence, Dec 2, 2026

In `docs/screenshots/`:

1. `01-flows-list.png` — Flows list showing
   `bike_sharing.main_pipeline` (with the tutorial flows).
2. `02-flows-list-success-1251.png` — the same list after the
   third successful run: `main_pipeline`, Success, Wed Dec 2,
   12:51 AM.
3. `03-execute-dialog.png` — the Execute dialog:
   "This flow has no inputs."

Still to capture in the lab if wanted: the execution topology /
Gantt with all five tasks green, the `quality_checks` log showing
"Quality checks SUCCESS", and pgAdmin with the four `count(*)`
queries after a run. The failed executions (22:23 and 22:34 UTC,
red `ingest` task, `ModuleNotFoundError: No module named
'scripts'`) are recorded in §8 above; their logs are in the
Kestra `logs` table for execution `2tVgdDWYYWGnHW2bs1Nkvi`.
