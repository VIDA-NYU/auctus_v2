# Configuration

Auctus v2 is configured with **environment variables**, plus two JSON files
for the ingestion pipeline. Every variable has a default for local development,
so a fresh checkout runs without setting anything except the optional Portkey key.

Where each setup gets its values:

| Setup | Where variables are set |
|---|---|
| `docker-compose.yml` / `docker-compose-local-backend.yml` | `environment:` in the compose file, plus `backend/.env` (for `PORTKEY_API_KEY`) |
| Backend run on your machine (`python3 main.py`) | Your shell. `backend/.env` is **not** loaded automatically. |
| HSRN deployment | The `auctus-v2-config` ConfigMap and `auctus-v2-secrets` Secret in [auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config) |

---

## Backend and worker

### Services

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `OPENSEARCH_HOST` | `localhost` | backend, worker | OpenSearch host |
| `OPENSEARCH_PORT` | `9200` | backend, worker | OpenSearch port |
| `OPENSEARCH_USER` / `OPENSEARCH_PASSWORD` | unset | backend, worker | OpenSearch credentials, if security is enabled (`OPENSEARCH_USERNAME` / `OPENSEARCH_PASS` also work) |
| `MINIO_ENDPOINT` | `localhost:9000` | backend, worker | MinIO host and port |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | `minioadmin` / `minioadmin` | backend, worker | MinIO credentials. Always set real values in a deployment. |
| `REDIS_HOST` | `redis` (worker), `localhost` (ingestion driver) | worker, ingestion driver | Redis host for the ARQ queue |
| `REDIS_PORT` | `6379` | worker, ingestion driver | Redis port |
| `DASHBOARDS_URL` | `http://localhost:5601` | `storage.initialize_os` | OpenSearch Dashboards, where the init script creates index patterns |

### Data locations

These choose which copy of the catalog is read and written. See
[Catalog versions](catalog-versions.md).

| Variable | Default | Purpose |
|---|---|---|
| `AUCTUS_INDEX_NAME` | `auctus_catalog_master` | OpenSearch index of search documents |
| `PROFILE_BUCKET_NAME` | `auctus-dataset-profiles` | MinIO bucket of full profiles |
| `COLUMN_TYPES_BUCKET_NAME` | `auctus-column-types` | MinIO bucket of StraTyper runs (semantic types of columns; see [Architecture](architecture.md#6-semantic-types-of-columns-stratyper)) |
| `AUCTUS_PORTALS_INDEX_NAME` | `auctus_portals_metadata` | OpenSearch index of portal summaries |

### Semantic types (StraTyper)

Read by `backend/run_stratyper.py` (see [Architecture](architecture.md#6-semantic-types-of-columns-stratyper)).

| Variable | Default | Purpose |
|---|---|---|
| `STRATYPER_PROVIDER` | `portkey` | LLM provider: `portkey`, `ollama`, `openai` or `openrouter` |
| `STRATYPER_MODEL` | `@vertexai/gemini-2.5-flash` | LLM model (its own setting, not `AUTODDG_MODEL`) |
| `STRATYPER_LLM_OPTIONS` | with `portkey`: `{"thinking": {"type": "enabled", "budget_tokens": 0}}` | Extra options for each LLM request (JSON). The default turns off Gemini's "thinking": the same short answers, 2–5 times faster |
| `STRATYPER_THRESHOLD` | `0.75` | How similar columns must be (by name and by values, 0–1) to be grouped and get the same type; higher is stricter |
| `STRATYPER_MIN_CLUSTER_SIZE` | `2` | Columns a group needs to get a type |
| `STRATYPER_WORK_DIR` | `/tmp/stratyper` | Folder for the samples and StraTyper's intermediate results |

### Search and API

| Variable | Default | Purpose |
|---|---|---|
| `DEFAULT_DESCRIPTION_SOURCE` | `original` | Which description the keyword (BM25) search ranks on: `original` (portal description), `ufd` (AutoDDG user-focused) or `sfd` (AutoDDG search-focused). The compose files and HSRN set `sfd`. |
| `SEMANTIC_MIN_SIMILARITY` | `0.2` | Minimum cosine similarity for a semantic (k-NN) match in `/api/v1/search`. Relevant matches score about 0.22-0.6 with `all-MiniLM-L6-v2`, nonsense queries at most about 0.12. Lower it to return looser matches. |
| `ALLOWED_ORIGINS` | `http://localhost:5173,http://localhost:5174` | Comma-separated origins allowed to call the API from a browser (CORS) |
| `PHOTON_URL` | `https://photon.komoot.io` | Geocoder used to suggest places by name as users type in the Spatial filter ([Places API](api/places.md)). What users type there is sent to this server. Point it at a self-hosted Photon if traffic outgrows the public server's fair use. |
| `PLACES_USER_AGENT` | `Auctus/2 (+https://github.com/VIDA-NYU/auctus_v2)` | How the backend identifies itself to the geocoder |

### Ingestion worker

| Variable | Default | Purpose |
|---|---|---|
| `ARQ_MAX_JOBS` | `4` | Datasets one worker processes at the same time. Each job profiles a sample (or the whole dataset with `--full-dataset`) and calls the LLM, so raise this only with enough CPU. |
| `ARQ_JOB_TIMEOUT` | `21600` (6 h) | Seconds one dataset may take before the worker gives up on it. Full-dataset profiling of a table with tens of millions of rows downloads several GB before profiling starts. |
| `PORTKEY_API_KEY` | unset | NYU Portkey key, used by the worker for AutoDDG and by the backend to understand natural-language queries ([Interpret API](api/interpret.md)). Without it, descriptions are skipped and queries are searched as typed. **Secret:** keep it in `backend/.env` (git-ignored) or a Kubernetes Secret. |
| `PORTKEY_BASE_URL` | `https://ai-gateway.apps.cloud.rt.nyu.edu/v1/` | Portkey gateway URL |
| `AUTODDG_MODEL` | `@vertexai/gemini-2.5-flash` | LLM used by AutoDDG |
| `RERANK_ENABLED` | `true` | Let the LLM reorder the top results. Same LLM and backup as for the queries. |
| `QUERY_MODEL` | `AUTODDG_MODEL` | LLM used by the backend to understand natural-language queries. The query is sent to it through the Portkey gateway. |
| `QUERY_FALLBACK_URL` | unset | Backup LLM for natural-language queries, used when Portkey fails (no key, invalid key, outage, timeout): the base URL of any OpenAI-compatible server, e.g. Ollama at `http://ollama:11434/v1`. Unset: no backup, and queries are searched as typed when Portkey fails. Docker Compose sets it to the Ollama on the host machine. |
| `QUERY_FALLBACK_MODEL` | `qwen2.5:7b` | Model name on the backup server |
| `QUERY_FALLBACK_API_KEY` | unset | Key for the backup server, if it needs one (Ollama doesn't) |
| `QUERY_FALLBACK_TIMEOUT` | `60` | Seconds to wait for the backup LLM. A local model is slower, especially on its first call, while it loads. |
| `PORTKEY_RETRY_SECONDS` | `300` | After Portkey fails, how long only the backup is used before Portkey is tried again, so searches don't wait on Portkey while it is down |

---

## Frontend

| Variable | Default | Purpose |
|---|---|---|
| `VITE_API_URL` | `http://localhost:8000` | Base URL the browser uses to call the API |

`VITE_API_URL` is read when the frontend is **built**, not when it runs: pass it
as a build argument (`docker build --build-arg VITE_API_URL=...`). The images
published by CI are built with `/api`, a relative path. The browser then calls
`/api` on whatever host serves the page, and the Kubernetes ingress forwards
it to the backend.

---

## Ingestion pipeline files

`backend/config/config.json` controls what the ingestion driver crawls and how:

| Setting | Default | Purpose |
|---|---|---|
| `active_providers` | `["socrata", "ckan"]` | [Providers](providers.md) to crawl |
| `providers.socrata.registry_file` | `socrata.json` | List of Socrata portals, in `backend/config/` |
| `providers.ckan.domains` | `[]` | CKAN portals to crawl (none yet) |
| `pipeline_settings.max_sample_rows` | `500` | Rows downloaded per dataset for profiling, unless the whole dataset is profiled |
| `pipeline_settings.max_sample_bytes` | `2100000` | Size cap on each sample |
| `pipeline_settings.profile_full_dataset` | `false` | Download and profile every row of each dataset instead of a sample. Leave it off: it is much slower, so it should be asked for on purpose, for one run, with `--full-dataset` ([details](installation.md#ingest-real-data)). |
| `pipeline_settings.http_timeout_seconds` | `30.0` | Timeout for requests to the portals |
| `pipeline_settings.development_safeguards` | enabled, 3 portals, 4 datasets per portal | Default cap on every ingest run. The stricter of this and the command-line limits applies. Lift it for one run with `--no-safeguards` ([details](installation.md#ingest-real-data)). |

Both files are copied into the backend and worker images, so changes need an
image rebuild (`docker compose up -d --build`, or a new CI build for HSRN).
