# Contributing

!!! abstract "In short"
    1. **Run it locally** with Docker, and load a copy of the live catalog (2,350 datasets).
    2. **Make your change** on a branch and check it locally.
    3. **Merge it to `main`.** GitHub builds new images (~4 min).
    4. **Deploy it:** `make set-tag TAG=sha-xxxxxxx` and `make deploy` in the config repository.

    Steps 1 (the catalog copy) and 4 need [access to the cluster](#get-access-to-the-cluster), which you set up once.

---

## 1. Run it locally

You need [Docker](https://docs.docker.com/get-docker/) and Git; for frontend
work also [Node.js](https://nodejs.org/) 20.19+.

```bash
git clone https://github.com/VIDA-NYU/auctus_v2.git
cd auctus_v2
cp backend/.env_sample backend/.env    # optional: set PORTKEY_API_KEY; never commit this file
docker compose up -d --build           # http://localhost:5173
```

**Load the live catalog** (on the NYU network or VPN, with cluster access),
from the [config repository](https://github.com/VIDA-NYU/auctus_v2-hsrn-config):

```bash
make download-catalog                  # auctus-catalog.tar.gz, about 60 MB, 1 minute
docker exec -i auctus-backend python3 catalog_snapshot.py load - < auctus-catalog.tar.gz
```

You get the same datasets, descriptions and semantic types as the live site.
Download again whenever you want a newer copy. Without cluster access, load a
few datasets from the portals instead:
`docker exec auctus-backend python3 run_pipeline_ingest.py`.

More options: [Installation & Setup](installation.md).

---

## 2. Make your change

```bash
git switch main && git pull
git switch -c fix/short-description    # or feat/..., docs/...
```

| You change | Run | Check |
|---|---|---|
| Interface (`frontend/src/`) | `docker stop auctus-frontend`, then in `frontend/`: `npm install && npm run dev` (reloads as you edit) | the pages in the browser, `npm run lint`, `npm run build` |
| API or ingestion (`backend/`) | `docker compose up -d --build backend arq-worker` | the site, or the API at [localhost:8000/docs](http://localhost:8000/docs) |
| Docs (`docs/`) | `pip install -r docs/requirements.txt && mkdocs serve -a 127.0.0.1:8001` | [127.0.0.1:8001/auctus_v2/](http://127.0.0.1:8001/auctus_v2/) |

There are no automated tests yet, so check your change yourself.

!!! warning "Changes to what is stored for each dataset"
    New or changed fields in the search index or the profiles don't appear on
    the datasets already on the live site after a deploy. Talk to the team
    first; see [Releases that change what is stored](deployment.md#releases-that-change-what-is-stored).

---

## 3. Merge it to `main`

```bash
git add . && git commit -m "fix(frontend): what changed"   # style of the existing history
git push -u origin fix/short-description
```

Open the pull request from the link Git prints, and merge it (ask for a review
if you'd like one). Then wait for **Build & Publish Images** (GitHub →
Actions) to turn green. The images are tagged `sha-` plus the first 7
characters of the merge commit: `git log origin/main --oneline -1`.

---

## 4. Deploy it

In the [config repository](https://github.com/VIDA-NYU/auctus_v2-hsrn-config),
on the NYU network or VPN:

```bash
git pull
make status                             # wait if an ingest or stratyper job is Running
make set-tag TAG=sha-1234567
make deploy                             # restarts backend, worker and frontend (~2 min)
git commit -am "Deploy sha-1234567: what changed" && git push
```

- **Tell the team** before deploying: the site restarts for everyone.
- **Always commit the tag change**, or the next deploy brings back the old version.
- **Roll back:** `git revert` your deploy commit, push, and `make deploy`.
- The data stays: a deploy replaces only the app, not the catalog.
- `make reset-index` and `make delete-version` **delete live data**: never
  without agreeing with the team.

More commands: the [config repository's README](https://github.com/VIDA-NYU/auctus_v2-hsrn-config#readme).

---

## Get access to the cluster

Once. HSRN gives access by email, so start early.

1. Install [kubectl](https://kubernetes.io/docs/tasks/tools/#kubectl) and
   [kubelogin](https://github.com/int128/kubelogin/releases/latest) (on PATH
   as `kubectl-oidc_login`). On macOS: `brew install kubectl kubelogin`.
2. At [config.hsrn.nyu.edu](https://config.hsrn.nyu.edu/), click **Get your
   config**, sign in, and save the file as `~/.kube/config`.
3. Email [hsrn-support@nyu.edu](mailto:hsrn-support@nyu.edu) your NetID and
   ask to join the namespace **`auctus-v2`**. Do step 2 first. Students: your
   faculty or staff sponsor sends this email.
4. Ask a VIDA-NYU GitHub admin for write access to
   [auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config).
5. When HSRN confirms, check (on the NYU network or VPN; a browser opens to sign in):

    ```bash
    git clone https://github.com/VIDA-NYU/auctus_v2-hsrn-config.git
    cd auctus_v2-hsrn-config
    make check                          # "yes" and a list of pods
    ```

No API keys are needed: they are already on the cluster.

!!! tip "kubectl hangs while signing in"
    The sign-in may use port 8000, like the local backend. Run `docker stop
    auctus-backend`, sign in, then `docker start auctus-backend`.
