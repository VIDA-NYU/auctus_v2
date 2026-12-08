# NYC Open Data demo

A self-contained Auctus demo over a fixed set of 100 NYC Open Data
(`data.cityofnewyork.us`) datasets. Every dataset has its column profile and both
AutoDDG descriptions: the readable one (UFD, `autoddg_description`) and the
search-oriented one (SFD, `autoddg_search_description`). Search ranks on the SFD.

The demo runs from its own compose file, `docker-compose-nyc-demo.yml`, with its own
project name, volumes and ports. It never touches the indices or MinIO profiles of a
regular local Auctus (`docker-compose.yml` or `docker-compose-local-backend.yml`), and
both can run at the same time.

| Service | Address |
|---|---|
| Search UI | <http://localhost:5174> |
| API | <http://localhost:8001> |
| OpenSearch | <http://localhost:9201> |
| MinIO (API / console) | <http://localhost:9010> / <http://localhost:9011> |
| Redis | `localhost:6380` |

There are two ways to get the data:

- **[A. Restore a snapshot](#a-restore-a-snapshot)**: about a minute, no NYU VPN and no
  API key. Use this to show the demo.
- **[B. Build the index from scratch](#b-build-the-index-from-scratch)**: 10 to 25
  minutes, needs the NYU VPN and a Portkey key. Use this to change the dataset list or
  the count, or to make a new snapshot.

Once the data is in place it lives in Docker volumes and survives restarts; see
[Day to day](#day-to-day).

## Prerequisites

- Docker Desktop (or Docker Engine with the Compose plugin, v2.24 or newer), with
  about 4 GB of memory available.
- Git.
- The code:

    ```bash
    git clone https://github.com/VIDA-NYU/auctus_v2.git
    cd auctus_v2
    git checkout beck/nyc-index-demo
    ```

All commands below run from the repository root.

## A. Restore a snapshot

A snapshot is a folder with three files, about 3 MB in total:

```text
nyc-demo-snapshot/
  opensearch-data.tar.gz   # the auctus_catalog_master index
  minio-data.tar.gz        # the dataset profiles the UI's detail view reads
  SNAPSHOT.txt             # when and from which commit it was made
```

Get the folder from whoever made it (it is not in git), then:

```bash
scripts/nyc_demo_snapshot.sh import /path/to/nyc-demo-snapshot
```

```bash
docker compose -f docker-compose-nyc-demo.yml up -d --build opensearch minio backend frontend
```

The first `--build` takes a few minutes; later starts take seconds. Open
<http://localhost:5174> and search, for example, `taxi trips`.

The import only writes into empty demo volumes. If the demo already has data it stops
and tells you to wipe it first (`docker compose -f docker-compose-nyc-demo.yml down -v`).

## B. Build the index from scratch

### 1. Get on the NYU network and set the key

The AutoDDG descriptions come from `@vertexai/gemini-2.5-flash` through the NYU AI
gateway (`https://ai-gateway.apps.cloud.rt.nyu.edu/v1/`), which is only reachable on
the NYU network or VPN. Check from your machine:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -m 10 https://ai-gateway.apps.cloud.rt.nyu.edu/v1/models
```

`401` means the gateway is reachable (the request carried no key). `000` or a
timeout means you are not on the NYU network.

Put your Portkey key in `backend/.env`:

```bash
PORTKEY_API_KEY=...
```

Or keep the file elsewhere and point to it with `AUCTUS_ENV_FILE=/path/to/.env` in
front of the `docker compose` commands below. Do not commit the key.

### 2. Start the stack

```bash
docker compose -f docker-compose-nyc-demo.yml up -d --build
```

### 3. Ingest

```bash
docker compose -f docker-compose-nyc-demo.yml exec \
    -e AUCTUS_CONFIG=nyc_demo.json arq-worker python run_pipeline_ingest.py 100
```

The number at the end is how many datasets to ingest; it takes the first N ids of the
fixed list (up to 2,415). The command returns after about a minute, once every
dataset is queued. The worker then profiles and describes them in the background, four
at a time. Watch the count reach N:

```bash
curl -s localhost:9201/auctus_catalog_master/_count
```

### 4. Check the result

Every document should have both descriptions and a column profile, and no errors:

```bash
curl -s 'localhost:9201/auctus_catalog_master/_search?size=500&_source=title,errors,autoddg_description,autoddg_search_description,profiler_metadata.nb_columns' \
  | python3 -c '
import sys, json
hits = json.load(sys.stdin)["hits"]["hits"]
docs = [h["_source"] for h in hits]
print("docs", len(docs))
print("UFD ", sum(bool(d.get("autoddg_description")) for d in docs))
print("SFD ", sum(bool(d.get("autoddg_search_description")) for d in docs))
print("columns", sum(bool((d.get("profiler_metadata") or {}).get("nb_columns")) for d in docs))
for h in hits:
    if h["_source"].get("errors"):
        print("error:", h["_id"], h["_source"]["errors"])
'
```

If descriptions are missing, the gateway was not reachable during the run (the worker
log shows `Request timed out`: `docker compose -f docker-compose-nyc-demo.yml logs arq-worker`).
Wipe and run again; datasets already in the index are skipped, so a partial run cannot
be patched in place:

```bash
docker compose -f docker-compose-nyc-demo.yml down -v
```

### What is ingested

- **Config:** `backend/config/nyc_demo.json`. One portal (`data.cityofnewyork.us`),
  `EXPLICIT` strategy, development safeguards off, samples of up to 500 rows per
  dataset. The default `config.json` is unchanged; this file is used only when
  `AUCTUS_CONFIG=nyc_demo.json` is set.
- **Dataset list:** `backend/config/nyc_demo_ids.json`. A snapshot of the tabular
  datasets in the Socrata catalog's default order, taken on 2026-12-03, so the same N
  always gives the same datasets.
- **Excluded datasets:** ten ids under `excluded` in that file were dropped from the
  list: seven whose sampled CSV fails to parse (pandas `EOF inside string`), which leaves
  them without a column profile, and three very large tables whose sample request times
  out on the portal, which leaves them out of the index.

Both files are copied into the image, so rebuild after editing them (`--build` in the
start command above).

### Save a snapshot

```bash
scripts/nyc_demo_snapshot.sh export /path/to/nyc-demo-snapshot
```

This briefly stops OpenSearch and MinIO so the copy is consistent, then starts them
again. Share the folder; it is the input to [A](#a-restore-a-snapshot). The tarballs are
raw volume copies and depend on the OpenSearch and MinIO versions pinned in
`docker-compose-nyc-demo.yml`.

## Put it on HSRN

The deployed site takes data as a [catalog version](catalog-versions.md): a folder of
`<id>_profile.json` files that the cluster turns into its own index and profile bucket,
with no re-ingest. Export the demo's data into that format:

```bash
mkdir -p catalog-nyc-open-data-100
docker compose -f docker-compose-nyc-demo.yml exec -T arq-worker \
    python3 catalog_versions.py export master - | tar xzf - -C catalog-nyc-open-data-100
```

Then, from a checkout of
[VIDA-NYU/auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config) with
`kubectl` access to `auctus-v2` (see [Deployment](deployment.md)):

```bash
make publish V=nyc-open-data-100 DIR=/path/to/catalog-nyc-open-data-100
```

```bash
make use-version V=nyc-open-data-100
```

`publish` only adds the version; `use-version` switches the shared site to it, so tell
the team first. `make use-version V=master` switches back.

## Using the demo

- **UI:** <http://localhost:5174>.
- **API**, the same search the UI runs:

    ```bash
    curl -s -X POST localhost:8001/api/v1/search \
      -H 'Content-Type: application/json' \
      -d '{"keywords": "taxi trips", "limit": 5}'
    ```

- **A dataset's full profile:**

    ```bash
    curl -s localhost:8001/api/datasets/t29m-gskq/profile
    ```

- **OpenSearch directly:**

    ```bash
    curl -s 'localhost:9201/auctus_catalog_master/_search?q=taxi&_source=title'
    ```

## Day to day

Stop the demo; the data stays:

```bash
docker compose -f docker-compose-nyc-demo.yml stop
```

Start it again, ready in seconds:

```bash
docker compose -f docker-compose-nyc-demo.yml start
```

The data survives `stop`, `down` without `-v`, Docker restarts and reboots. Only
`down -v` deletes it; after that, restore a snapshot or rebuild.

Remove the demo completely, including its data and images:

```bash
docker compose -f docker-compose-nyc-demo.yml down -v --rmi local
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Bind for 0.0.0.0:9201 failed: port is already allocated` (or 8001, 5174, ...) | Another service uses that port. Stop it, or change the left-hand side of the port mapping in `docker-compose-nyc-demo.yml`. If you change the API port, also change `VITE_API_URL` and rebuild the frontend. |
| UI loads but search shows nothing or a network error | The API is still starting or failed: `docker compose -f docker-compose-nyc-demo.yml logs backend`. |
| Worker log shows `Request timed out`; documents have no `autoddg_*` fields | Not on the NYU network, or `PORTKEY_API_KEY` is missing. See [step 1](#1-get-on-the-nyu-network-and-set-the-key). |
| `import` says a volume `already has data` | The demo already has data. Use it as is, or wipe it with `down -v` and import again. |
| The ingest uses an old dataset list | The config is baked into the image. Start with `--build`. |
