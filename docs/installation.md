# Local Development Setup

Auctus v2 runs locally with Docker Compose. There are two compose files. Pick one
depending on what you are working on:

| You want to… | Use | What runs in Docker |
|---|---|---|
| Run everything the way it runs in production | `docker-compose.yml` | Everything: OpenSearch, Dashboards, MinIO, Redis, ARQ worker, FastAPI backend, frontend |
| Work on the backend (API) code | `docker-compose-local-backend.yml` | Everything **except** the backend, which you run on your machine with hot-reload |

In both setups the frontend is served by a container on
[http://localhost:5173](http://localhost:5173), and the ingestion worker runs in
a container.

---

## 📋 Prerequisites

* **Docker & Docker Compose**
* **Git**
* **Python 3.11+**, only if you run the backend or scripts on your machine
* **Node.js 18+ & npm**, only if you work on the frontend with the Vite dev server
* An **NYU Portkey API key**, for AutoDDG descriptions (optional, see below)

### AutoDDG API key

The ingestion worker generates dataset descriptions with
[AutoDDG](architecture.md#5-autoddg-the-nyu-portkey-gateway), which calls an LLM
through the NYU Portkey gateway. AutoDDG is built into the worker image; it only
needs your API key:

```bash
cp backend/.env_sample backend/.env
# edit backend/.env and set PORTKEY_API_KEY=<your NYU Portkey key>
```

`backend/.env` is git-ignored and must never be committed. Without the key,
ingestion still runs and the description step is skipped.

---

## 🐳 Option A: Full stack in Docker

From the repository root:

```bash
docker compose up -d --build
```

`--build` (re)builds the backend, worker and frontend images from your working
copy. Use it the first time and whenever you change code; without it, Compose
reuses the images it built before.

Open [http://localhost:5173](http://localhost:5173). The API is on
[http://localhost:8000](http://localhost:8000).

---

## 🐍 Option B: Backend on your machine

Start everything except the backend:

```bash
docker compose -f docker-compose-local-backend.yml up -d --build
```

Then, in a second terminal, set up and start the backend:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip3 install -r requirements.txt

python3 main.py                    # API on http://localhost:8000
```

The frontend container on [http://localhost:5173](http://localhost:5173) calls
the backend on `localhost:8000`, so it uses the backend you just started.

!!! note "Settings for a backend on your machine"
    `python3 main.py` does **not** read `backend/.env`, and the defaults are
    for local development (OpenSearch on `localhost:9200`, MinIO on
    `localhost:9000`, …). One default differs from the Docker setups: search
    ranks on the original portal description unless you set
    `DEFAULT_DESCRIPTION_SOURCE=sfd`. See [Configuration](configuration.md).

### Working on the frontend

The frontend container already uses port 5173. To work on the frontend with
the Vite dev server and hot-reload, stop that container first:

```bash
docker stop auctus-frontend
cd frontend
npm install
npm run dev        # http://localhost:5173
```

---

## OpenSearch indexes

You don't need to create the indexes yourself: the backend creates any missing
index with the right mappings when it starts, and so does the ingestion driver.

To start over with an **empty** catalog, run:

```bash
python3 -m storage.initialize_os      # or: docker exec auctus-backend python3 -m storage.initialize_os
```

!!! warning
    This **deletes and recreates** the catalog index (`auctus_catalog_master`)
    and the portals index, wiping all ingested datasets. The profiles in MinIO
    are kept. Use it only when you deliberately want an empty catalog, for
    example after changing the index mapping.

To try the interface without ingesting real data, you can load sample datasets
(from `backend/data/synthetic_datasets.json`):

```bash
python3 seed_synthetic.py
```

---

## 🔄 Ingest real data

The ingestion driver discovers datasets on the configured portals and queues
them for the worker, which samples, profiles and describes each one (see
[Architecture](architecture.md#the-end-to-end-data-lifecycle)). From `backend/`:

```bash
python3 run_pipeline_ingest.py [LIMIT] [--max-portals N] [--no-safeguards] [--full-dataset [--max-size-gb GB]]
```

| Option | Meaning |
|---|---|
| `LIMIT` | Maximum datasets **per portal** (default 10). Only tables count: maps, files and links are left out. |
| `--max-portals N` | Crawl only the first N portals in `backend/config/socrata.json` (NYC Open Data is first) |
| `--no-safeguards` | Ignore `development_safeguards` for this run (see below) |
| `--full-dataset` | Download and profile **every row** of each dataset instead of a sample (see below) |
| `--max-size-gb GB` | With `--full-dataset`: leave out datasets larger than GB for this run (see below) |

`backend/config/config.json` has `development_safeguards` **enabled** by
default. It caps every run at 3 portals and 4 datasets per portal, so nobody
starts hundreds of LLM calls by accident. All of these are maximums, so the
stricter value wins. The first log line shows the limits actually used.

```bash
python3 run_pipeline_ingest.py 1                                    # 1 dataset from each of 3 portals
python3 run_pipeline_ingest.py                                      # 4 from each of 3 portals (LIMIT 10 capped to 4)
python3 run_pipeline_ingest.py 50 --max-portals 1 --no-safeguards   # 50 datasets from NYC Open Data
```

!!! warning
    `--no-safeguards` without `--max-portals` crawls **all** portals in the
    registry (about 60). Even a small `LIMIT` then means hundreds of datasets,
    each with an LLM call.

### Profiling the whole dataset

By default the worker profiles only a **sample** of each dataset: its first
`max_sample_rows` rows (500). That is fast, but the statistics, plots, and
temporal and spatial coverage then describe those rows only, not the dataset.

`--full-dataset` downloads every row of each dataset and profiles all of it.
It is much slower (large tables are millions of rows and several GB), so it is
**off by default** and has to be asked for on each run: rebuilding the index,
or re-running the ingest, never profiles in full unless the command says so.

```bash
python3 run_pipeline_ingest.py 100 --max-portals 1 --no-safeguards --full-dataset
```

- A run with `--full-dataset` also profiles again, in full, the datasets
  already indexed from a sample, even if they haven't changed at the source.
  A run without it never replaces a full profile with a sample: unchanged
  datasets are skipped as usual.
- Each record says how it was profiled in `profile_mode` (`"full"` or
  `"sample"`), and the first log lines show the mode of the run.
- The mode is set per run and travels with each queued dataset, so editing
  the config while jobs are queued doesn't change them.
- Whole datasets come from the portal's bulk export (for Socrata,
  `/api/v3/views/{id}/export.csv`), which streams at several MB/s: a table with
  tens of millions of rows is several GB and takes tens of minutes to download.
  One dataset may take up to `ARQ_JOB_TIMEOUT` seconds (default 6 hours; see
  [Configuration](configuration.md)). The worker needs that much free disk in
  its temporary folder for each dataset it processes at once.
- Run long full ingests where the network stays up (e.g. on HSRN, not on a
  laptop that may sleep): a dropped connection restarts that dataset's download.
- A full run queues the **smallest datasets first**, so as many as possible are
  indexed early. The driver estimates each dataset's size before queuing it:
  rows x columns x 14 bytes, which errs on the large side.

#### Small datasets first, big ones later

`--max-size-gb` leaves out the datasets estimated above a size, so one run can
index most of a portal quickly and a later run adds the big ones, all profiled
in full:

```bash
# 1. Every NYC table estimated under 1 GB (about 95% of ~2,400)
python3 run_pipeline_ingest.py 3000 --max-portals 1 --no-safeguards --full-dataset --max-size-gb 1
# 2. Later: the rest. Datasets indexed in step 1 are unchanged and skipped.
python3 run_pipeline_ingest.py 3000 --max-portals 1 --no-safeguards --full-dataset
```

- The log lists each dataset left out, with its estimate. Datasets whose size
  can't be estimated are left out too.
- If an estimate is too low, the worker stops the download when it passes the
  cap, and leaves the dataset out rather than profile part of it.

The driver only queues work. Follow the worker's progress with:

```bash
docker logs -f auctus-arq-worker
```

Datasets already in the index whose source hasn't changed since are skipped, so
ingestion can be re-run safely to pick up new or updated datasets.

---

## 🧭 Service endpoints

| Service | URL | Purpose |
|---|---|---|
| Frontend | [http://localhost:5173](http://localhost:5173) | Web application |
| Backend API | [http://localhost:8000](http://localhost:8000) | REST API ([OpenAPI docs](http://localhost:8000/docs)) |
| OpenSearch | [http://localhost:9200](http://localhost:9200) | Search index |
| OpenSearch Dashboards | [http://localhost:5601](http://localhost:5601) | Index browsing and administration |
| MinIO console | [http://localhost:9001](http://localhost:9001) | Profile storage (login `minioadmin` / `minioadmin`) |
| MinIO API | [http://localhost:9000](http://localhost:9000) | S3-compatible endpoint |

---

## 🚀 Quick start

```bash
# Full stack in Docker
cp backend/.env_sample backend/.env              # add PORTKEY_API_KEY
docker compose up -d --build
docker exec auctus-backend python3 run_pipeline_ingest.py
# open http://localhost:5173
```

??? warning "🔄 Resetting the environment"

    This permanently removes all local data: OpenSearch indexes, MinIO
    profiles and Redis state.

    ```bash
    docker compose down -v          # add -f docker-compose-local-backend.yml if you use that file
    docker compose up -d --build
    ```

    The indexes are recreated empty when the backend starts. Then ingest again.
