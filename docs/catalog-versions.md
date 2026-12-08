# Catalog versions

A **catalog version** is one complete copy of the data Auctus shows: the search
documents in OpenSearch plus the full profile of each dataset in MinIO. The
ingestion pipeline writes the version called **`master`**. Other versions can sit
next to it, and the site can be switched between them in seconds.

The main use is **testing improvements to profiling or descriptions**. Someone
working on atlas-profiler or AutoDDG can upload their output as a new version and
look at it on the deployed site. They don't redeploy Auctus, re-run the ingest,
or touch `master`.

| Version | OpenSearch index | MinIO bucket |
|---|---|---|
| `master` | `auctus_catalog_master` | `auctus-dataset-profiles` |
| any other `<name>` | `auctus_catalog_<name>` | `auctus-profiles-<name>` |

The backend serves the version named by `AUCTUS_INDEX_NAME` and
`PROFILE_BUCKET_NAME` (see [Configuration](configuration.md#data-locations)).

---

## On the HSRN deployment

You need `kubectl` access to the `auctus-v2` namespace and a clone of
[auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config).
Nothing else is needed locally: the commands run inside the worker pod, which has
the app code and the embedding model.

```bash
make versions                                          # list versions, and which one the site shows
make export  V=master      DIR=./catalog-master        # download a version (also a backup)
make publish V=profiler-v2 DIR=./catalog-profiler-v2   # upload a folder as a new version (not shown yet)
make use-version V=profiler-v2                         # the site now shows profiler-v2 (~30 s)
make use-version V=master                              # back to the original
make delete-version V=profiler-v2                      # remove a version you no longer need
```

### Typical workflow

1. **Get a starting point.** Download the current profiles:
   `make export V=master DIR=./base`.
2. **Generate your version.** Re-profile and/or re-describe the datasets with your
   improved tool. Write the results to a new folder in the format below.
3. **Upload it.** `make publish V=<name> DIR=<folder>`. Nothing on the site
   changes yet. Add `REPLACE=1` to overwrite your own earlier upload with the same name.
4. **Look at it.** `make use-version V=<name>`, then open the site.
5. **Switch back** when you're done: `make use-version V=master`.

!!! warning "One shared site"
    `use-version` changes what **everyone** sees on the site. Tell the team before
    switching, and switch back to `master` when you're done.

---

## Folder format

The folder holds the same JSON the worker stores in MinIO, one file per dataset:

```text
<folder>/
  manifest.json                     # written by export; ignored by publish
  profiles/
    8wbx-tsch_profile.json
    vx8i-nprf_profile.json
    ...
```

Each `<dataset_id>_profile.json` must:

- be named after its `id` (`<id>_profile.json`);
- contain `id`, `title`, `domain` (e.g. `data.cityofnewyork.us`) and `provider`
  (e.g. `socrata`).

Everything else is the usual profile: `description`, `autoddg_description`,
`autoddg_search_description`, `profiler_metadata`, `spatial_coverage`,
`temporal_coverage`, `types`, `download_url`, `landing_page_url`, and so on. If
the two links are missing, publish fills them in the search index from the
[provider](providers.md#dataset-links). Publish also rebuilds `spatial_coverage`
in the search index from `profiler_metadata.spatial_coverage`, so the spatial
filter only uses locations found in the data. An export of `master`
already has all of these, so editing an export is the easiest way to get the format
right. For what's inside `profiler_metadata`, see the
[Profiler metadata field reference](profiler-metadata.md).

### What publish does

1. **Validates every file** before writing anything: valid JSON, required fields
   and file names. If any file is invalid, it lists all the problems and
   uploads nothing.
2. **Uploads the profiles unchanged** to the version's MinIO bucket.
3. **Builds the search documents** from the profiles with the same code the worker
   uses, including the embedding, and indexes them with the app's index mapping.
   You never write OpenSearch documents yourself.

---

## Rules

- **Names** use lowercase letters, digits and hyphens, e.g. `profiler-v2` or
  `autoddg-prompt-b`.
- **`master` is protected.** It can't be published over or deleted; only the
  ingestion pipeline writes it. To restore a backup, publish it under a new name
  (e.g. `restore-2026-12-04`) and switch to it.
- **No accidental overwrites.** An existing version is only replaced with
  `REPLACE=1`.
- **The active version can't be deleted.** Switch away first.
  `delete-version` also asks you to type the version name.
- **Only the website follows `use-version`.** Ingestion always writes to `master`,
  and `make deploy` doesn't change which version is shown.
- **Portals are shared.** The portal list (`auctus_portals_metadata`) is the same
  for all versions.

---

## Running it locally

The commands come from `backend/catalog_versions.py`, which you can also run
against your local Docker setup from `backend/`:

```bash
python3 catalog_versions.py list
python3 catalog_versions.py export  master       ./catalog-master
python3 catalog_versions.py publish profiler-v2  ./catalog-profiler-v2 [--replace]
python3 catalog_versions.py delete  profiler-v2
```

To make your local backend serve a version, start it with the version's names:

```bash
AUCTUS_INDEX_NAME=auctus_catalog_profiler-v2 \
PROFILE_BUCKET_NAME=auctus-profiles-profiler-v2 \
python3 main.py
```
