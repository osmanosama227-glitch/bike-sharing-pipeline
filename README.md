# Bike Sharing Analytics Pipeline

Data Engineering course. Phase 1: proposal and environment setup. Phase 2: containerized ingestion and raw storage. Phase 3: cleaning, relational modelling and data quality. Phase 4: Kestra orchestration.

An end-to-end pipeline for the UCI Bike Sharing dataset (`hour.csv`, 17,379 hourly rows, 2011 to 2012):

```
hour.csv (UCI) -> Python Ingestion -> PostgreSQL (staging -> core -> marts) -> Metabase Dashboard
```

Kestra is the orchestration layer across this pipeline (scheduling, triggering, monitoring and managing runs).
Docker Compose runs PostgreSQL 16, pgAdmin 4, the ingestion container and Kestra 2.0 (with its own `kestra-postgres` metadata database). Metabase comes in a later phase.

## Analytical questions

1. How does hourly demand differ between working days, weekends and holidays, and when does it peak?
2. How do weather and temperature affect rentals, for casual versus registered users?
3. How did monthly demand and the user mix change from 2011 to 2012, and what is the seasonal pattern?

Full details: [`docs/Phase1_Proposal.pdf`](docs/Phase1_Proposal.pdf).

## Prerequisites

- Docker Desktop (or Docker Engine) with the Compose plugin
- Git

## Run the environment

```bash
git clone <repo-url>
cd bike-sharing-pipeline

cp .env.example .env        # then edit the passwords in .env
# Also set POSTGRES_PASSWORD_B64 in .env to the base64 of POSTGRES_PASSWORD
# (Kestra reads it as SECRET_POSTGRES_PASSWORD):
#   PowerShell: [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('your_password'))
docker compose up -d
docker compose ps           # postgres should show "healthy"
```

| Service  | URL / address              | Notes                                   |
|----------|----------------------------|-----------------------------------------|
| pgAdmin  | http://localhost:5050      | Login with `PGADMIN_DEFAULT_EMAIL` and `PGADMIN_DEFAULT_PASSWORD` from `.env` |
| PostgreSQL | `localhost:5432`         | Database, user and password from `.env` |
| Kestra   | http://localhost:8080      | Flow `bike_sharing.main_pipeline`; see Phase 4 below. Give Docker Desktop at least 4 GiB RAM for Kestra. |

### Connect pgAdmin to PostgreSQL

1. Open http://localhost:5050 and log in.
2. Right-click **Servers**, then **Register > Server**.
3. **General** tab: Name = `bike-postgres`.
4. **Connection** tab:
   - Host name/address: `postgres`
   - Port: `5432`
   - Maintenance database: value of `POSTGRES_DB`
   - Username / Password: values of `POSTGRES_USER` / `POSTGRES_PASSWORD`

### How the containers talk to each other

Both services are on the Docker network `bike_net`. Inside that network a container reaches another one by its
**service name**, so pgAdmin uses host `postgres` (not `localhost`, which would point to the pgAdmin container itself).
From your laptop, use `localhost` and the published ports.

### Data persistence

Data lives in the named volumes `postgres_data` and `pgadmin_data`.

```bash
docker compose down        # stops containers, data is kept
docker compose up -d       # data is still there
docker compose down -v     # WARNING: also deletes the volumes
```

### Optional: create the draft schema

```bash
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/01_create_schemas_and_tables.sql
```

(On Windows PowerShell, open pgAdmin's Query Tool and run the file instead.)

## Phase 3: cleaning, relational modelling & data quality

```bash
docker compose up -d --build
docker compose run --rm ingestion python -m scripts.ingest
docker compose run --rm ingestion python -m scripts.clean          # pre-load checks + clean -> staging.clean_bike_hourly
docker compose run --rm ingestion python -m scripts.load_core      # clean -> core.dim_date + core.fact_rentals
docker compose run --rm ingestion python -m scripts.run_sql sql/02_marts_views.sql
docker compose run --rm ingestion python -m scripts.run_quality_checks   # 8 SQL checks, exits 1 on failure
docker compose run --rm ingestion python -m scripts.test_cleaning  # 11 unit tests, no DB needed
docker compose run --rm ingestion python -m scripts.test_quality_fail --scenario invalid_temperature
```

Verified result on the real dataset: raw 17,379 → clean 17,379 → fact 17,379, 731 dates, 0 rejected, total rentals 3,292,679. Humidity is NULL in 22 rows (all 2011-03-10, sensor fault), feels-like is NULL in 2 rows (2011-01-22), windspeed 0 is kept in 2,180 rows. Full rules, thresholds and the ER diagram: [`DATA_QUALITY.md`](DATA_QUALITY.md) and [`docs/phase3_notes.md`](docs/phase3_notes.md).

## Phase 4: Kestra orchestration

Kestra 2.0 is in `docker-compose.yml` (services `kestra` + `kestra-postgres`, its own metadata database — never the project DB). The flow is [`flows/main_pipeline.yaml`](flows/main_pipeline.yaml):

```
ingest -> clean -> load_core -> create_views -> quality_checks
```

Trigger: daily, cron `0 7 * * *`, timezone Africa/Cairo. Every step reuses the same Python module already run by hand, in the `bike-ingestion:phase3` image, so there is one code path, not a second copy of the SQL in YAML. Idempotency is in the tasks (TRUNCATE + INSERT for ingestion / fact load, ON CONFLICT for dimensions, CREATE OR REPLACE for views) — run the flow twice and the counts stay 17,379 / 17,379 / 731.

```bash
docker compose up -d --build
docker network ls   # confirm bike-sharing-pipeline_bike_net exists (the flow's networkMode)
# Open http://localhost:8080 — bike_sharing.main_pipeline should already be listed
# (--flow-path /flows). Click Execute, watch the topology go green, then Execute again
# and check the counts in pgAdmin to prove no duplicates.
```

Full setup, schedule, idempotency proof, debugging table and live screenshots: [`docs/phase4_notes.md`](docs/phase4_notes.md). Live test Dec 2, 2026 on a Windows + Docker Desktop laptop: three consecutive SUCCESS executions (00:36, 00:47, 00:51 Cairo), counts raw / clean / fact 17,379, dim_date 731, rejected 0 after every run.

## Phase 2: ingestion and raw storage

```bash
docker compose up -d --build      # starts postgres, pgadmin, then runs the ingestion container once
docker compose logs ingestion     # source status, records fetched, SUCCESS line
docker compose run --rm ingestion # run the ingestion again
docker compose run --rm ingestion python -m scripts.profile_raw   # raw data profile
```

Raw data lands in `staging.stg_bike_hourly` (all columns TEXT, untouched) and in `data/landing/` (not committed).
Each run is recorded in `audit.ingestion_log`. Details and the list of data quality issues: [`docs/phase2_notes.md`](docs/phase2_notes.md).

If you created `staging.stg_bike_hourly` in Phase 1, drop it once (`DROP TABLE staging.stg_bike_hourly;`) so it is recreated
with the raw TEXT columns.

## Repository structure

```
docs/               proposal, architecture diagram, data dictionary
scripts/            Python extraction, validation, transformation and loading
sql/                schema creation, tables, quality checks, marts views
flows/              Kestra YAML orchestration flows
data/raw/hour.csv   source dataset
docker-compose.yml  PostgreSQL 16, pgAdmin 4 and the ingestion service
Dockerfile          ingestion image
.env.example        environment variables without secrets
requirements.txt    Python dependencies
```
## Team

| Name | ID | Role |
|------|----|------|
| [Mohamed Ahmed Fathy Ahmed] | [ID]  |
| [Osman Osama Osman ] | [ID]  |


## Roadmap

- [x] Phase 1: proposal, architecture, Docker + PostgreSQL + pgAdmin
- [x] Phase 2: containerized ingestion, raw storage, execution log, raw profiling
- [x] Phase 3: cleaning, relational modelling, SQL views, data quality checks + bad-data test
- [x] Phase 4: Kestra orchestration, scheduled end-to-end flow, idempotent re-runs
  - [x] Lab-machine check, Dec 2, 2026: `docker compose up -d --build`, Kestra 2.0.14 up, flow run three times successfully, counts unchanged (17,379 / 17,379 / 731), screenshots in `docs/phase4_notes.md` §9
