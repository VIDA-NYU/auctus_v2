# Auctus v2

Auctus v2 is a dataset discovery and search tool for open data portals. It
crawls portals such as NYC Open Data, profiles a sample of each dataset
([atlas-profiler](https://pypi.org/project/atlas-profiler/)), generates
plain-language descriptions with an LLM ([AutoDDG](https://pypi.org/project/autoddg/)
via the NYU Portkey gateway), and makes everything searchable by keyword,
meaning, location and time.

- **Live system:** https://auctus-v2.users.hsrn.nyu.edu (NYU network or VPN)
- **Documentation:** https://vida-nyu.github.io/auctus_v2/
- **Deployment config:** [VIDA-NYU/auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config)

**Stack:** FastAPI backend · ARQ ingestion worker (Redis) · OpenSearch (search
index) · MinIO (full dataset profiles) · React + Vite frontend.

## Quick start

Requires Docker with Docker Compose.

```bash
# 1. Optional: Portkey API key for AutoDDG descriptions (skipped without it)
cp backend/.env_sample backend/.env      # set PORTKEY_API_KEY; never commit this file

# 2. Build and start everything
docker compose up -d --build

# 3. Ingest some real datasets (about 10 with the default settings)
docker exec auctus-backend python3 run_pipeline_ingest.py
docker logs -f auctus-arq-worker         # watch them being profiled and described
```

Open http://localhost:5173. The search indexes are created automatically when
the backend starts.

### Working on the backend

To run the API on your machine with hot-reload, start everything else with
the second compose file:

```bash
docker compose -f docker-compose-local-backend.yml up -d --build

cd backend
python3 -m venv .venv && source .venv/bin/activate
pip3 install -r requirements.txt
python3 main.py                           # http://localhost:8000
```

To work on the frontend with the Vite dev server, stop the frontend container
first (`docker stop auctus-frontend`), then run `npm install && npm run dev` in
`frontend/`.

## Local services

| Service | URL |
|---|---|
| Frontend | http://localhost:5173 |
| Backend API | http://localhost:8000 ([OpenAPI docs](http://localhost:8000/docs)) |
| OpenSearch | http://localhost:9200 |
| OpenSearch Dashboards | http://localhost:5601 |
| MinIO console | http://localhost:9001 (`minioadmin` / `minioadmin`) |

## Good to know

- **Ingestion limits:** `run_pipeline_ingest.py [LIMIT] [--max-portals N] [--no-safeguards]`.
  `LIMIT` is the maximum number of datasets per portal. By default,
  `development_safeguards` in `backend/config/config.json` also caps runs at 3
  portals and 4 datasets per portal; the stricter limit wins.
  `--no-safeguards` lifts that cap for one run. Combine it with
  `--max-portals`, or it crawls all ~60 portals. Example: `50 --max-portals 1
  --no-safeguards` ingests 50 NYC datasets.
- **Re-running ingestion is safe:** datasets that are already indexed and
  unchanged at the source are skipped.
- **Check a dataset's AutoDDG description:**

  ```bash
  curl -s "localhost:9200/auctus_catalog_master/_doc/<dataset_id>" | python3 -c \
    'import sys,json;print(json.load(sys.stdin)["_source"].get("autoddg_description"))'
  ```

- **Empty the catalog:** `python3 -m storage.initialize_os` (from `backend/`,
  or via `docker exec auctus-backend ...`) **deletes** and recreates the search
  indexes. To wipe everything, including profiles, run `docker compose down -v`.

## Documentation

| Topic | Page |
|---|---|
| How the system works | [Architecture](https://vida-nyu.github.io/auctus_v2/architecture/) |
| Full local setup | [Installation & Setup](https://vida-nyu.github.io/auctus_v2/installation/) |
| Environment variables and pipeline settings | [Configuration](https://vida-nyu.github.io/auctus_v2/configuration/) |
| Images, CI and the HSRN deployment | [Deployment](https://vida-nyu.github.io/auctus_v2/deployment/) |
| Running it with a copy of the live catalog, deploying a change yourself, cluster access | [Contributing](https://vida-nyu.github.io/auctus_v2/contributing/) |
| Trying new profiles or descriptions on the live site | [Catalog Versions](https://vida-nyu.github.io/auctus_v2/catalog-versions/) |
| Search API request/response format and query logic | [backend/README.md](backend/README.md) |

The documentation site is built from [`docs/`](docs/) with MkDocs and
published automatically on every push to `main`. To preview it locally:

```bash
pip install -r docs/requirements.txt
mkdocs serve -a 127.0.0.1:8001            # http://127.0.0.1:8001/auctus_v2/
```
