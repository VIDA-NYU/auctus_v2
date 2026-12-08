# Deployment (HSRN)

Auctus v2 runs on the NYU **HSRN** Kubernetes cluster at
**[https://auctus-v2.users.hsrn.nyu.edu](https://auctus-v2.users.hsrn.nyu.edu)**,
in the `auctus-v2` namespace. The site is reachable from the NYU network or VPN only.

Deployment is split across two repositories:

| Repository | Role |
|---|---|
| [VIDA-NYU/auctus_v2](https://github.com/VIDA-NYU/auctus_v2) (this one) | Application code. CI builds the container images. |
| [VIDA-NYU/auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config) | Kubernetes manifests and `make` commands. Decides which image version runs. |

The full operating guide (install, secrets, day-to-day commands,
troubleshooting) is in the
[auctus_v2-hsrn-config README](https://github.com/VIDA-NYU/auctus_v2-hsrn-config#readme).
This page explains how the pieces fit together.

---

## Container images

The workflow `.github/workflows/build_images.yml` builds three images and
publishes them to the GitHub Container Registry:

| Image | Built from | Runs |
|---|---|---|
| `ghcr.io/vida-nyu/auctus-v2-backend` | `backend/Dockerfile`, target `backend` | FastAPI API (uvicorn) |
| `ghcr.io/vida-nyu/auctus-v2-worker` | `backend/Dockerfile`, target `worker` | ARQ ingestion worker |
| `ghcr.io/vida-nyu/auctus-v2-frontend` | `frontend/Dockerfile` | React app served by nginx |

**When images are built:** on every push to `main` (including merged pull
requests), on `v*` git tags, and when started manually from the Actions tab
("Build & Publish Images", *Run workflow*).

**Tags:**

| Tag | Example | Use |
|---|---|---|
| `sha-<7 characters of the commit>` | `sha-0746f01` | **Deployments pin this.** It never changes. |
| `main` | `main` | Latest build of `main`. Moves on every push. |
| `<version>` | `1.2.3`, `1.2` | Built from git tags `v1.2.3` |

**What's in the images:**

- All of them are built for `linux/amd64` (the HSRN nodes) and run as a
  non-root user.
- **Backend and worker** share a base image. It has CPU-only PyTorch and the
  `all-MiniLM-L6-v2` embedding model built in, so containers don't download
  it at startup.
- **Worker** also includes AutoDDG and atlas-profiler's geo-classification model,
  so it needs no internet access to PyPI or model hosts at runtime (it still
  calls the data portals and the Portkey gateway).
- **Frontend** is built with `VITE_API_URL=/api`, so the same image works on any
  hostname (see [Configuration](configuration.md#frontend)).

---

## What runs on the cluster

```text
https://auctus-v2.users.hsrn.nyu.edu      (HAProxy ingress, TLS provided by HSRN)
   ├── /api/*  → backend   FastAPI (the ingress strips the /api prefix)
   └── /*      → frontend  nginx + React

worker      ARQ ingestion worker (profiling + AutoDDG descriptions)
opensearch  search index           persistent volume (20 GiB SSD)
minio       dataset profiles       persistent volume (50 GiB)
redis       ingestion job queue    no volume
```

OpenSearch and MinIO keep their data on persistent volumes. **Deploying a new
version replaces only the app containers; the ingested catalog stays.** You
don't need to re-ingest after a deploy.

---

## Releasing a change

1. Merge the change to `main`. CI builds the images (about 4 minutes).
2. In `auctus_v2-hsrn-config`, point the deployment at the new build and apply it:

    ```bash
    make set-tag TAG=sha-<commit>
    make deploy
    ```

3. Commit and push the tag change in `auctus_v2-hsrn-config`, so that repo
   always records what is running. To roll back, revert that commit and
   `make deploy` again.

### One-off steps after some releases

Some changes need existing data to be updated once, after deploying:

| Release | Run once | What it does |
|---|---|---|
| Spatial coverage from real data | `kubectl -n auctus-v2 exec deploy/worker -c worker -- python3 fix_spatial_coverage.py --apply` | Removes the default New York City box that older ingests gave datasets without locations, and rebuilds every dataset's coverage from its stored profile. Run without `--apply` first to see the changes. Add `--version <name>` for a catalog version other than `master`. |

Settings (index names, description source, CORS, …) live in
`k8s/config.yaml` in the config repo. Secrets (Portkey key, MinIO credentials)
live in the `auctus-v2-secrets` Kubernetes Secret. They are created from a
local, git-ignored `secrets.env` with `make secrets` and are never committed.

---

## Ingesting data on the cluster

```bash
make ingest LIMIT=1                             # quick test: 1 dataset from each of 3 portals
make ingest LIMIT=50 PORTALS=1 SAFEGUARDS=off   # 50 datasets from NYC Open Data
make logs C=worker                              # follow progress
```

This runs the same ingestion driver as locally, as a Kubernetes Job.
`LIMIT`, `PORTALS` and `SAFEGUARDS=off` map to the driver's `LIMIT`,
`--max-portals` and `--no-safeguards`. The
[development safeguards](installation.md#ingest-real-data) cap every run at
3 portals and 4 datasets per portal unless you pass `SAFEGUARDS=off`.

To show data produced by a new profiler or AutoDDG version without
re-ingesting, use [Catalog versions](catalog-versions.md).
